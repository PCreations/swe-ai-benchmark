"""Acceptance tests for POST /v1/reprocess and POST /v1/config.

Expected numbers are derived from the SDE shipped in ``sde/``:
  Radio S (portion 1): Pyerite 8, Isogen 3, Nocxium 1, Zydrine 1
  Veldspar (portion 100, 0.1 m3): Tritanium 400
  Compressed Veldspar (portion 100, 0.001 m3): Tritanium 400
  Clear Icicle (ice, 1000 m3): Heavy Water 69, Liquid Ozone 35,
      Helium Isotopes 414, Strontium Clathrates 1
  Compressed Fullerite-C50 (gas, 0.1 m3): Fullerite-C50 1 (1 m3)
  Rifter (Frigate, packaged 2500 m3): Tritanium 13333, Pyerite 3333, Mexallon 1333
  Light Neutron Blaster II: Tritanium 1596, Pyerite 690, Mexallon 144,
      Robotics 1, Morphite 6, Particle Accelerator Unit 9
  Particle Accelerator Unit: Crystalline Carbonide 31, Fullerides 11,
      Hypersynaptic Fibers 1
  Veldspar's processing skill attribute -> "Simple Ore Processing"
"""

import json

import pytest

from conftest import JITA_STATION, JITA_SYSTEM, TRITANIUM, Server, order, prices_gz

APPROX = dict(abs=1e-6)


@pytest.fixture(scope="module")
def srv():
    s = Server().start()
    try:
        yield s
    finally:
        s.stop()


@pytest.fixture(scope="module")
def priced_srv():
    s = Server().start()
    try:
        orders = [
            order(1, TRITANIUM, 5.0, 1000, False, JITA_STATION, JITA_SYSTEM),
            order(2, TRITANIUM, 4.0, 1000, True, JITA_STATION, JITA_SYSTEM),
        ]
        r = s.post_bytes("/v1/prices?market=jita", prices_gz(orders))
        assert r.status == 200, r.body
        yield s
    finally:
        s.stop()


def post_json(server, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    return server.request("POST", path, data=json.dumps(payload).encode(), headers=h)


def reprocess(server, payload, key=None):
    headers = {"X-API-Key": key} if key else None
    return post_json(server, "/v1/reprocess", payload, headers)


def quantities(body):
    return {name: p["quantity"] for name, p in body["products"].items()}


def make_key(server, payload):
    r = post_json(server, "/v1/config", payload)
    assert r.status == 201, r.body
    key = r.json()["key"]
    assert isinstance(key, str) and key
    return key


# ------------------------------------------------------------ basic reprocess


def test_radio_s_half_scrap(srv):
    r = reprocess(srv, {"items": {"Radio S": 1}, "efficiency": {"scrap": 0.5}})
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Pyerite": 4, "Isogen": 1}


def test_rounding_after_aggregation(srv):
    # 2 portions: nocxium 2*1*0.5 = 1 surfaces (per-portion rounding would drop it)
    r = reprocess(srv, {"items": {"Radio S": 2}, "efficiency": {"scrap": 0.5}})
    assert r.status == 201, r.body
    assert quantities(r.json()) == {
        "Pyerite": 8,
        "Isogen": 3,
        "Nocxium": 1,
        "Zydrine": 1,
    }


def test_response_shape_and_volumes(srv):
    r = reprocess(srv, {"items": {"Radio S": 1}, "efficiency": {"scrap": 0.5}})
    assert r.status == 201
    body = r.json()
    for section in ("inputs", "outputs"):
        assert set(body[section]) >= {"volume", "buy", "sell", "buy_5pct", "sell_5pct"}
    assert set(body["yields"]) >= {"ore", "gas", "scrap"}
    assert body["inputs"]["volume"] == pytest.approx(1.0, **APPROX)
    assert body["outputs"]["volume"] == pytest.approx(0.05, **APPROX)
    assert body["products"]["Pyerite"]["volume"] == pytest.approx(0.04, **APPROX)
    assert body["products"]["Isogen"]["volume"] == pytest.approx(0.01, **APPROX)
    for p in body["products"].values():
        assert set(p) >= {"quantity", "volume", "buy", "sell"}


def test_ore_portions_and_leftover(srv):
    r = reprocess(srv, {"items": {"Veldspar": 150}, "efficiency": {"ore": 0.5}})
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Tritanium": 200, "Veldspar": 50}
    assert body["products"]["Tritanium"]["volume"] == pytest.approx(2.0, **APPROX)
    assert body["products"]["Veldspar"]["volume"] == pytest.approx(5.0, **APPROX)
    assert body["inputs"]["volume"] == pytest.approx(15.0, **APPROX)
    assert body["outputs"]["volume"] == pytest.approx(7.0, **APPROX)


def test_less_than_one_portion_unchanged(srv):
    r = reprocess(srv, {"items": {"Veldspar": 99}, "efficiency": {"ore": 0.5}})
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Veldspar": 99}
    assert body["outputs"]["volume"] == pytest.approx(9.9, **APPROX)


def test_compressed_ore_uses_ore_efficiency(srv):
    r = reprocess(
        srv,
        {
            "items": {"Compressed Veldspar": 250},
            "efficiency": {"ore": 0.5, "gas": 1.0, "scrap": 0.1},
        },
    )
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Tritanium": 400, "Compressed Veldspar": 50}
    assert body["inputs"]["volume"] == pytest.approx(0.25, abs=0.006)


def test_default_ore_efficiency(srv):
    r = reprocess(srv, {"items": {"Veldspar": 100}, "efficiency": {}})
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Tritanium": 362}
    assert body["yields"]["ore"] == pytest.approx(0.9063, **APPROX)


def test_ice_uses_ore_efficiency_and_zero_omitted(srv):
    r = reprocess(
        srv,
        {
            "items": {"Clear Icicle": 1},
            "efficiency": {"ore": 0.9063, "gas": 0.1, "scrap": 0.1},
        },
    )
    assert r.status == 201, r.body
    body = r.json()
    # Strontium Clathrates: floor(1 * 0.9063) = 0 -> omitted
    assert quantities(body) == {
        "Heavy Water": 62,
        "Liquid Ozone": 31,
        "Helium Isotopes": 375,
    }
    assert body["inputs"]["volume"] == pytest.approx(1000.0, **APPROX)


def test_compressed_gas_uses_gas_efficiency(srv):
    r = reprocess(
        srv,
        {
            "items": {"Compressed Fullerite-C50": 100},
            "efficiency": {"ore": 0.1, "gas": 0.95, "scrap": 0.1},
        },
    )
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Fullerite-C50": 95}
    assert body["products"]["Fullerite-C50"]["volume"] == pytest.approx(95.0, **APPROX)
    assert body["inputs"]["volume"] == pytest.approx(10.0, **APPROX)
    assert body["yields"]["gas"] == pytest.approx(0.95, **APPROX)


def test_default_gas_efficiency(srv):
    r = reprocess(srv, {"items": {"Compressed Fullerite-C50": 100}, "efficiency": {}})
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Fullerite-C50": 95}


def test_ship_scrap_default_and_packaged_volume(srv):
    r = reprocess(srv, {"items": {"Rifter": 1}, "efficiency": {}})
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Tritanium": 7333, "Pyerite": 1833, "Mexallon": 733}
    assert body["inputs"]["volume"] == pytest.approx(2500.0, **APPROX)
    assert body["outputs"]["volume"] == pytest.approx(98.99, **APPROX)
    assert body["yields"]["scrap"] == pytest.approx(0.55, **APPROX)


def test_non_reprocessable_item_unchanged(srv):
    r = reprocess(srv, {"items": {"Tritanium": 1000}, "efficiency": {}})
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Tritanium": 1000}
    assert body["products"]["Tritanium"]["volume"] == pytest.approx(10.0, **APPROX)
    assert body["inputs"]["volume"] == pytest.approx(10.0, **APPROX)
    assert body["outputs"]["volume"] == pytest.approx(10.0, **APPROX)


def test_multiple_items_merge_products(srv):
    r = reprocess(
        srv,
        {"items": {"Veldspar": 100, "Tritanium": 10}, "efficiency": {"ore": 0.5}},
    )
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Tritanium": 210}
    assert body["inputs"]["volume"] == pytest.approx(10.1, **APPROX)
    assert body["outputs"]["volume"] == pytest.approx(2.1, **APPROX)


# ------------------------------------------------------------------ drill down


def test_no_drill_down_by_default(srv):
    r = reprocess(srv, {"items": {"Light Neutron Blaster II": 10}, "efficiency": {}})
    assert r.status == 201, r.body
    assert quantities(r.json()) == {
        "Tritanium": 8778,
        "Pyerite": 3795,
        "Mexallon": 792,
        "Robotics": 5,
        "Morphite": 33,
        "Particle Accelerator Unit": 49,
    }


def test_drill_down(srv):
    r = reprocess(
        srv,
        {
            "items": {"Light Neutron Blaster II": 10},
            "efficiency": {},
            "drill_down": True,
        },
    )
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {
        "Tritanium": 8778,
        "Pyerite": 3795,
        "Mexallon": 792,
        "Robotics": 5,
        "Morphite": 33,
        "Crystalline Carbonide": 835,
        "Fullerides": 296,
        "Hypersynaptic Fibers": 26,
    }
    # inputs: 10 * 5 m3; outputs volume = sum of products after drill-down
    assert body["inputs"]["volume"] == pytest.approx(50.0, **APPROX)
    expected_out = (8778 + 3795 + 792 + 33 + 835) * 0.01 + 5 * 3 + 296 * 0.15 + 26 * 0.6
    assert body["outputs"]["volume"] == pytest.approx(round(expected_out, 2), abs=0.011)


def test_drill_down_false_explicit(srv):
    r = reprocess(
        srv,
        {"items": {"Radio S": 1}, "efficiency": {"scrap": 0.5}, "drill_down": False},
    )
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Pyerite": 4, "Isogen": 1}


# --------------------------------------------------------------------- errors


def test_unknown_items_404(srv):
    r = reprocess(
        srv,
        {
            "items": {"Zzz Not An Item": 1, "Radio S": 1, "Aaa Bogus Thing": 2},
            "efficiency": {},
        },
    )
    assert r.status == 404, r.body
    assert r.json() == {
        "error": "UNKNOWN_ITEMS",
        "details": ["Aaa Bogus Thing", "Zzz Not An Item"],
    }


@pytest.mark.parametrize("qty", [0, -5])
def test_non_positive_quantity_rejected(srv, qty):
    r = reprocess(srv, {"items": {"Radio S": qty}, "efficiency": {}})
    assert 400 <= r.status < 500, r.body


def test_bad_api_key_401(srv):
    r = reprocess(
        srv, {"items": {"Radio S": 1}, "efficiency": {}}, key="definitely-not-a-key"
    )
    assert r.status == 401, r.body
    assert r.json() == {"code": "BAD_API_KEY"}


# -------------------------------------------------------------------- pricing


def test_pricing_null_without_market_data(srv):
    r = reprocess(srv, {"items": {"Radio S": 1}, "efficiency": {}, "market": "Jita"})
    assert r.status == 201, r.body
    body = r.json()
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is None
    for p in body["products"].values():
        assert p["buy"] is None and p["sell"] is None


def test_pricing_null_when_market_null(priced_srv):
    r = reprocess(
        priced_srv, {"items": {"Tritanium": 1}, "efficiency": {}, "market": None}
    )
    assert r.status == 201, r.body
    body = r.json()
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is None
    assert body["products"]["Tritanium"]["buy"] is None
    assert body["products"]["Tritanium"]["sell"] is None


def test_pricing_null_when_market_omitted(priced_srv):
    r = reprocess(priced_srv, {"items": {"Tritanium": 1}, "efficiency": {}})
    assert r.status == 201, r.body
    body = r.json()
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is None


def test_pricing_with_hub_market(priced_srv):
    r = reprocess(
        priced_srv, {"items": {"Tritanium": 1}, "efficiency": {}, "market": "Jita"}
    )
    assert r.status == 201, r.body
    body = r.json()
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == pytest.approx(4.0, **APPROX)
        assert body[section]["sell"] == pytest.approx(5.0, **APPROX)
        assert body[section]["buy_5pct"] == pytest.approx(4.0, **APPROX)
        assert body[section]["sell_5pct"] == pytest.approx(5.0, **APPROX)
    assert body["products"]["Tritanium"]["buy"] == pytest.approx(4.0, **APPROX)
    assert body["products"]["Tritanium"]["sell"] == pytest.approx(5.0, **APPROX)


def test_pricing_totals_scale_with_quantity(priced_srv):
    r = reprocess(
        priced_srv, {"items": {"Tritanium": 10}, "efficiency": {}, "market": "Jita"}
    )
    assert r.status == 201, r.body
    body = r.json()
    assert body["inputs"]["sell"] == pytest.approx(50.0, **APPROX)
    assert body["inputs"]["buy"] == pytest.approx(40.0, **APPROX)
    assert body["outputs"]["sell"] == pytest.approx(50.0, **APPROX)
    assert body["outputs"]["buy"] == pytest.approx(40.0, **APPROX)


# --------------------------------------------------------------------- config


def test_config_returns_key(srv):
    r = post_json(srv, "/v1/config", {})
    assert r.status == 201, r.body
    body = r.json()
    assert set(body) == {"key"}
    assert isinstance(body["key"], str) and body["key"]


def test_config_full_payload_returns_key(srv):
    r = post_json(
        srv,
        "/v1/config",
        {
            "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
            "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5},
            "implant": "RX-804",
        },
    )
    assert r.status == 201, r.body
    assert r.json()["key"]


def test_default_config_ore_yield(srv):
    key = make_key(srv, {})
    r = reprocess(srv, {"items": {"Veldspar": 1000}, "efficiency": {"ore": 1.0}}, key=key)
    assert r.status == 201, r.body
    body = r.json()
    assert quantities(body) == {"Tritanium": 2000}


def test_max_config_ore_yield(srv):
    key = make_key(
        srv,
        {
            "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
            "skills": {
                "Reprocessing": 5,
                "Reprocessing Efficiency": 5,
                "Simple Ore Processing": 5,
            },
            "implant": "RX-804",
        },
    )
    # 53 * 1.12 * 1.055 * 1.15 * 1.10 * 1.10 * 1.04 = 90.63%
    r = reprocess(srv, {"items": {"Veldspar": 1000}, "efficiency": {"ore": 0.1}}, key=key)
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Tritanium": 3625}


def test_mid_config_ore_yield(srv):
    key = make_key(
        srv,
        {
            "structure": {"type": "athanor", "rig": "t1", "security": "lowsec"},
            "skills": {
                "Reprocessing": 4,
                "Reprocessing Efficiency": 2,
                "Simple Ore Processing": 3,
            },
            # Spec: RX-801 -> Im 0.01 (matches the 1.01 factor below);
            # RX-802 would be 0.02 per the spec.
            "implant": "RX-801",
        },
    )
    # 51 * 1.06 * 1.02 * 1.12 * 1.04 * 1.06 * 1.01 = 68.76%
    r = reprocess(srv, {"items": {"Veldspar": 1000}}, key=key)
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Tritanium": 2750}


def test_config_unrelated_processing_skill_ignored(srv):
    # Veldspar is driven by "Simple Ore Processing"; other ore skills do not apply
    key = make_key(srv, {"skills": {"Ice Processing": 5}})
    r = reprocess(srv, {"items": {"Veldspar": 1000}}, key=key)
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Tritanium": 2000}


def test_config_gas_yield(srv):
    key = make_key(srv, {"skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5}})
    # 50 * 1.15 * 1.10 = 63.25%
    r = reprocess(
        srv,
        {"items": {"Compressed Fullerite-C50": 1000}, "efficiency": {"gas": 1.0}},
        key=key,
    )
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Fullerite-C50": 632}


def test_config_scrap_default_is_50(srv):
    key = make_key(srv, {})
    r = reprocess(srv, {"items": {"Rifter": 1}, "efficiency": {"scrap": 1.0}}, key=key)
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Tritanium": 6666, "Pyerite": 1666, "Mexallon": 666}


def test_config_scrap_skill_max_55(srv):
    key = make_key(
        srv,
        {
            "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
            "skills": {
                "Scrapmetal Processing": 5,
                "Reprocessing": 5,
                "Reprocessing Efficiency": 5,
            },
            "implant": "RX-804",
        },
    )
    r = reprocess(srv, {"items": {"Rifter": 1}}, key=key)
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Tritanium": 7333, "Pyerite": 1833, "Mexallon": 733}


def test_config_null_fields_use_defaults(srv):
    key = make_key(srv, {"structure": None, "skills": None, "implant": None})
    r = reprocess(srv, {"items": {"Veldspar": 1000}}, key=key)
    assert r.status == 201, r.body
    assert quantities(r.json()) == {"Tritanium": 2000}


def test_config_keys_are_reusable(srv):
    key = make_key(srv, {})
    for _ in range(2):
        r = reprocess(srv, {"items": {"Veldspar": 1000}}, key=key)
        assert r.status == 201, r.body
        assert quantities(r.json()) == {"Tritanium": 2000}


@pytest.mark.parametrize(
    "payload,field",
    [
        ({"structure": {"type": "space_castle"}}, "type"),
        ({"structure": {"type": "citadel", "rig": "t3"}}, "rig"),
        ({"structure": {"security": "wormhole"}}, "security"),
        ({"implant": "RX-999"}, "implant"),
    ],
)
def test_config_invalid_enum(srv, payload, field):
    r = post_json(srv, "/v1/config", payload)
    assert r.status == 404, r.body
    body = r.json()
    assert body["code"] == "INVALID_VALUE"
    assert field in body["path"]
    assert isinstance(body["message"], str) and body["message"]


def test_config_npc_station_with_rig_rejected(srv):
    r = post_json(srv, "/v1/config", {"structure": {"type": "npc_station", "rig": "t1"}})
    assert r.status == 404, r.body
    body = r.json()
    assert body["code"] == "INVALID_VALUE"
    assert "rig" in body["path"]
