"""Acceptance tests for /v1/reprocess and /v1/config (checkpoint 2)."""
import json

import pytest

from conftest import JITA_STATION, JITA_SYSTEM, TRITANIUM, order

PRICE_KEYS = ("volume", "buy", "sell", "buy_5pct", "sell_5pct")


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def post_json(server, path, payload, api_key=None):
    headers = {"Content-Type": "application/json"}
    if api_key is not None:
        headers["X-API-Key"] = api_key
    return server.request("POST", path, body=json.dumps(payload).encode("utf-8"),
                          headers=headers)


def reprocess(server, items, api_key=None, **extra):
    payload = {"items": items}
    payload.update(extra)
    return post_json(server, "/v1/reprocess", payload, api_key=api_key)


def make_key(server, payload):
    status, body = post_json(server, "/v1/config", payload)
    assert status == 201, body
    assert isinstance(body, dict) and isinstance(body.get("key"), str) and body["key"], body
    return body["key"]


def quantities(body):
    return {name: p["quantity"] for name, p in body["products"].items()}


LOW = {"ore": 0.1, "gas": 0.1, "scrap": 0.1}


# ------------------------------------------------------- basic reprocessing

def test_radio_s_at_half_scrap(server):
    status, body = reprocess(server, {"Radio S": 1},
                             efficiency={"ore": 0.9, "gas": 0.9, "scrap": 0.5})
    assert status == 201, body
    assert quantities(body) == {"Pyerite": 4, "Isogen": 1}
    assert body["products"]["Pyerite"]["volume"] == approx(0.04)
    assert body["products"]["Isogen"]["volume"] == approx(0.01)
    assert body["inputs"]["volume"] == approx(1.0)
    assert body["outputs"]["volume"] == approx(0.05)
    assert body["yields"]["scrap"] == approx(0.5)


def test_response_shape_and_null_prices_without_market_data(server):
    status, body = reprocess(server, {"Radio S": 1},
                             efficiency={"ore": 0.9, "gas": 0.9, "scrap": 0.5})
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert set(body[section]) == set(PRICE_KEYS), body
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is None, body
    assert set(body["yields"]) == {"ore", "gas", "scrap"}
    for p in body["products"].values():
        assert set(p) == {"quantity", "volume", "buy", "sell"}
        assert p["buy"] is None and p["sell"] is None


def test_rounding_happens_after_aggregating_portions(server):
    # Nocxium: 1 per Radio S * 0.5 -> 0 for one, but 2 * 1 * 0.5 = 1 for two.
    status, body = reprocess(server, {"Radio S": 2},
                             efficiency={"ore": 0.9, "gas": 0.9, "scrap": 0.5})
    assert status == 201, body
    assert quantities(body) == {"Pyerite": 8, "Isogen": 3, "Nocxium": 1, "Zydrine": 1}


def test_default_efficiencies_and_ore_portion_leftovers(server):
    # Veldspar portion 100 -> 400 Tritanium; default ore efficiency 0.9063.
    status, body = reprocess(server, {"Veldspar": 250})
    assert status == 201, body
    assert quantities(body) == {"Tritanium": 725, "Veldspar": 50}
    assert body["products"]["Tritanium"]["volume"] == approx(7.25)
    assert body["products"]["Veldspar"]["volume"] == approx(5.0)
    assert body["inputs"]["volume"] == approx(25.0)
    assert body["outputs"]["volume"] == approx(12.25)
    assert body["yields"]["ore"] == approx(0.9063)


def test_default_scrap_efficiency_is_55_percent(server):
    status, body = reprocess(server, {"Light Neutron Blaster II": 10})
    assert status == 201, body
    q = quantities(body)
    assert q["Particle Accelerator Unit"] == 49
    assert q["Robotics"] == 5
    assert q["Morphite"] == 33
    assert q["Mexallon"] == 792


def test_less_than_one_portion_is_returned_unchanged(server):
    status, body = reprocess(server, {"Veldspar": 99})
    assert status == 201, body
    assert quantities(body) == {"Veldspar": 99}
    assert body["products"]["Veldspar"]["volume"] == approx(9.9)


def test_compressed_ore_uses_ore_efficiency(server):
    status, body = reprocess(server, {"Compressed Veldspar": 100},
                             efficiency={"ore": 0.5, "gas": 0.1, "scrap": 0.1})
    assert status == 201, body
    assert quantities(body) == {"Tritanium": 200}
    assert body["inputs"]["volume"] == approx(0.1)


def test_ice_uses_ore_efficiency(server):
    status, body = reprocess(server, {"Clear Icicle": 2},
                             efficiency={"ore": 0.5, "gas": 0.1, "scrap": 0.1})
    assert status == 201, body
    assert quantities(body) == {
        "Heavy Water": 69, "Liquid Ozone": 35, "Helium Isotopes": 414,
        "Strontium Clathrates": 1,
    }
    assert body["products"]["Heavy Water"]["volume"] == approx(27.6)
    assert body["products"]["Helium Isotopes"]["volume"] == approx(12.42)
    assert body["inputs"]["volume"] == approx(2000.0)


def test_compressed_gas_uses_gas_efficiency(server):
    status, body = reprocess(server, {"Compressed Amber Mykoserocin": 10},
                             efficiency={"ore": 0.1, "gas": 0.5, "scrap": 0.1})
    assert status == 201, body
    assert quantities(body) == {"Amber Mykoserocin": 5}
    assert body["products"]["Amber Mykoserocin"]["volume"] == approx(50.0)
    assert body["inputs"]["volume"] == approx(10.0)


def test_ships_use_scrap_efficiency_and_packaged_volume(server):
    status, body = reprocess(server, {"Rifter": 1},
                             efficiency={"ore": 0.9, "gas": 0.9, "scrap": 0.5})
    assert status == 201, body
    assert body["inputs"]["volume"] == approx(2500.0)
    assert quantities(body) == {"Tritanium": 6666, "Pyerite": 1666, "Mexallon": 666}


def test_non_reprocessable_item_passes_through(server):
    status, body = reprocess(server, {"Tritanium": 100, "Radio S": 1},
                             efficiency={"ore": 0.9, "gas": 0.9, "scrap": 0.5})
    assert status == 201, body
    q = quantities(body)
    assert q["Tritanium"] == 100
    assert body["products"]["Tritanium"]["volume"] == approx(1.0)
    assert q["Pyerite"] == 4 and q["Isogen"] == 1
    assert body["inputs"]["volume"] == approx(2.0)
    assert body["outputs"]["volume"] == approx(1.05)


def test_materials_rounding_to_zero_are_omitted(server):
    status, body = reprocess(server, {"Radio S": 1},
                             efficiency={"ore": 0.9, "gas": 0.9, "scrap": 0.1})
    assert status == 201, body
    assert quantities(body) == {}
    assert body["outputs"]["volume"] == approx(0.0)


# --------------------------------------------------------------- drill down

def test_without_drill_down_components_are_kept(server):
    status, body = reprocess(server, {"Light Neutron Blaster II": 10}, drill_down=False)
    assert status == 201, body
    q = quantities(body)
    assert q["Particle Accelerator Unit"] == 49
    assert "Hypersynaptic Fibers" not in q


def test_drill_down_reprocesses_outputs(server):
    status, body = reprocess(server, {"Light Neutron Blaster II": 10}, drill_down=True)
    assert status == 201, body
    q = quantities(body)
    assert q["Hypersynaptic Fibers"] == 26
    assert q["Crystalline Carbonide"] == 835
    assert q["Fullerides"] == 296
    assert "Particle Accelerator Unit" not in q
    assert q["Robotics"] == 5
    assert q["Morphite"] == 33
    expected_volume = sum(
        body["products"][n]["volume"] for n in body["products"])
    assert body["outputs"]["volume"] == approx(round(expected_volume, 2))
    assert body["products"]["Hypersynaptic Fibers"]["volume"] == approx(15.6)
    assert body["inputs"]["volume"] == approx(50.0)


# ------------------------------------------------------------- validation

def test_unknown_items_404_sorted(server):
    status, body = reprocess(server, {"Zzz Not An Item": 1, "Radio S": 1,
                                      "Aaa Bogus": 3})
    assert status == 404, body
    assert body == {"error": "UNKNOWN_ITEMS",
                    "details": ["Aaa Bogus", "Zzz Not An Item"]}


@pytest.mark.parametrize("qty", [0, -5])
def test_non_positive_quantity_rejected(server, qty):
    status, body = reprocess(server, {"Radio S": qty})
    assert 400 <= status < 500, body


def test_bad_api_key_401(server):
    status, body = reprocess(server, {"Radio S": 1}, api_key="definitely-not-a-key")
    assert status == 401, body
    assert body == {"code": "BAD_API_KEY"}


# ------------------------------------------------------------------ config

def test_config_empty_returns_key(server):
    status, body = post_json(server, "/v1/config", {})
    assert status == 201, body
    assert set(body) == {"key"}
    assert isinstance(body["key"], str) and body["key"]


def test_config_full_returns_key(server):
    make_key(server, {
        "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
        "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5},
        "implant": "RX-804",
    })


def test_config_nulls_allowed(server):
    make_key(server, {"structure": None, "skills": None, "implant": None})


@pytest.mark.parametrize("payload,fragment", [
    ({"structure": {"type": "bogus"}}, "type"),
    ({"structure": {"type": "citadel", "rig": "t3"}}, "rig"),
    ({"structure": {"security": "wormhole"}}, "security"),
    ({"implant": "RX-999"}, "implant"),
])
def test_config_invalid_enum_404(server, payload, fragment):
    status, body = post_json(server, "/v1/config", payload)
    assert status == 404, body
    assert body.get("code") == "INVALID_VALUE", body
    assert isinstance(body.get("path"), str) and fragment in body["path"], body
    assert isinstance(body.get("message"), str) and body["message"], body


def test_default_config_key_gives_50_percent_ore(server):
    key = make_key(server, {})
    # efficiency in the body must be ignored when a valid key is present
    status, body = reprocess(server, {"Veldspar": 100}, api_key=key,
                             efficiency={"ore": 0.9, "gas": 0.9, "scrap": 0.9})
    assert status == 201, body
    assert quantities(body) == {"Tritanium": 200}


def test_default_config_key_gives_50_percent_scrap(server):
    key = make_key(server, {})
    status, body = reprocess(server, {"Rifter": 1}, api_key=key)
    assert status == 201, body
    assert quantities(body) == {"Tritanium": 6666, "Pyerite": 1666, "Mexallon": 666}


def test_max_config_ore_yield_with_processing_skill(server):
    key = make_key(server, {
        "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
        "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5,
                   "Simple Ore Processing": 5},
        "implant": "RX-804",
    })
    # 53 * 1.12 * 1.055 * 1.15 * 1.10 * 1.10 * 1.04 = 90.63%
    status, body = reprocess(server, {"Veldspar": 1000}, api_key=key)
    assert status == 201, body
    assert quantities(body) == {"Tritanium": 3625}


def test_ore_yield_without_matching_processing_skill(server):
    key = make_key(server, {
        "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
        "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5,
                   "Ice Processing": 5},
        "implant": "RX-804",
    })
    # Veldspar is governed by Simple Ore Processing -> Op = 0 -> 82.39%
    status, body = reprocess(server, {"Veldspar": 1000}, api_key=key)
    assert status == 201, body
    assert quantities(body) == {"Tritanium": 3295}


def test_mixed_config_ore_yield(server):
    key = make_key(server, {
        "structure": {"type": "citadel", "rig": "t1", "security": "lowsec"},
        "skills": {"Reprocessing": 3, "Reprocessing Efficiency": 2,
                   "Simple Ore Processing": 4},
        "implant": "RX-801",
    })
    # 51 * 1.06 * 1.00 * 1.09 * 1.04 * 1.08 * 1.01 = 66.85%
    status, body = reprocess(server, {"Veldspar": 1100}, api_key=key)
    assert status == 201, body
    assert quantities(body) == {"Tritanium": 2941}


def test_ice_yield_uses_ice_processing_skill(server):
    key = make_key(server, {
        "structure": {"type": "athanor"},
        "skills": {"Ice Processing": 5},
    })
    # 50 * 1.02 * 1.10 = 56.10% ; 100 Clear Icicle -> 6900 Heavy Water base
    status, body = reprocess(server, {"Clear Icicle": 100}, api_key=key)
    assert status == 201, body
    q = quantities(body)
    assert q["Heavy Water"] == 3870  # floor(6900 * 0.561) = 3870.9
    assert q["Helium Isotopes"] == 23225  # floor(41400 * 0.561) = 23225.4


def test_scrap_ignores_structure_and_uses_scrapmetal_skill(server):
    key = make_key(server, {
        "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
        "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5,
                   "Scrapmetal Processing": 5},
        "implant": "RX-804",
    })
    status, body = reprocess(server, {"Rifter": 1}, api_key=key)
    assert status == 201, body
    # 55% scrap
    assert quantities(body) == {"Tritanium": 7333, "Pyerite": 1833, "Mexallon": 733}


def test_scrap_with_structure_but_no_scrap_skill_is_50(server):
    key = make_key(server, {
        "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
        "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5},
        "implant": "RX-804",
    })
    status, body = reprocess(server, {"Light Neutron Blaster II": 10}, api_key=key)
    assert status == 201, body
    assert quantities(body)["Particle Accelerator Unit"] == 45


def test_api_key_drill_down_uses_config_yields(server):
    key = make_key(server, {"skills": {"Scrapmetal Processing": 5}})
    status, body = reprocess(server, {"Light Neutron Blaster II": 10}, api_key=key,
                             drill_down=True)
    assert status == 201, body
    assert quantities(body)["Hypersynaptic Fibers"] == 26


def test_api_key_is_reusable(server):
    key = make_key(server, {})
    for _ in range(2):
        status, body = reprocess(server, {"Veldspar": 100}, api_key=key)
        assert status == 201, body
        assert quantities(body) == {"Tritanium": 200}


# ------------------------------------------------------------------ pricing

def trit_hub_book():
    return [
        order(900, TRITANIUM, 5.0, 1000, False),
        order(901, TRITANIUM, 4.0, 1000, True),
        # Better prices outside the hub system (Perimeter): ignored.
        # QA round 3: orders elsewhere in the hub's *system* do count as hub
        # prices (reference priced books with no order at the hub station),
        # so these were moved from the Jita system to Perimeter.
        order(902, TRITANIUM, 1.0, 1000, False, location_id=1035466617946,
              system_id=30000144),
        order(903, TRITANIUM, 9.0, 1000, True, location_id=1035466617946,
              system_id=30000144),
    ]


def test_prices_use_hub_prices(server):
    assert server.upload_prices(trit_hub_book())[0] == 200
    status, body = reprocess(server, {"Tritanium": 100}, market="Jita")
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
        # QA cp3 round 2: 5% depth is pooled over every loaded order
        # (2000 units per side, 5% = 100 units at the best prices 9.0 / 1.0).
        assert body[section]["buy_5pct"] == approx(900.0), body
        assert body[section]["sell_5pct"] == approx(100.0), body
    p = body["products"]["Tritanium"]
    assert p["buy"] is not None and p["sell"] is not None


def test_market_null_with_data_uses_jita(server):
    # QA round 1 (reproc_base & co.) expected prices for `"market": null`
    # whenever market data was loaded; the reference falls back to Jita.
    assert server.upload_prices(trit_hub_book())[0] == 200
    status, body = reprocess(server, {"Tritanium": 100}, market=None)
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
    p = body["products"]["Tritanium"]
    assert p["buy"] is not None and p["sell"] is not None
    assert body["inputs"]["volume"] == approx(1.0)


def test_market_without_data_gives_null_prices(server):
    status, body = reprocess(server, {"Tritanium": 100}, market="Jita")
    assert status == 201, body
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is None, body
