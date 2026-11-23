"""POST /v1/reprocess and POST /v1/config (reprocessing checkpoint).

Expected numbers are derived from the bundled SDE (invTypes / invTypeMaterials /
dgmTypeAttributes), e.g. Veldspar: portion 100, volume 0.1, 400 Tritanium per
portion; Radio S: 8 Pyerite, 3 Isogen, 1 Nocxium, 1 Zydrine.
"""
import json

import pytest

from conftest import AMARR_STATION, AMARR_SYSTEM, order

TRITANIUM, PYERITE, ISOGEN = 34, 35, 37
RADIO_S = 239


def post_json(client, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return client.request("POST", path, data=json.dumps(payload).encode("utf-8"),
                          headers=h)


def reprocess(client, payload, key=None):
    headers = {"X-API-Key": key} if key is not None else None
    return post_json(client, "/v1/reprocess", payload, headers)


def make_key(client, payload):
    r = post_json(client, "/v1/config", payload)
    assert r.status == 201, r.body
    key = r.json()["key"]
    assert isinstance(key, str) and key
    return key


def qty(body, name):
    return body["products"][name]["quantity"]


def eff(ore=0.9063, gas=0.95, scrap=0.55):
    return {"ore": ore, "gas": gas, "scrap": scrap}


def assert_yield(value, expected_fraction):
    # Accept either a 0-1 multiplier or a percentage representation.
    assert (value == pytest.approx(expected_fraction, abs=1e-4)
            or value == pytest.approx(expected_fraction * 100, abs=1e-2)), value


# ------------------------------------------------------------ basic reprocess
def test_spec_example_radio_s_half_efficiency(server):
    r = reprocess(server, {"items": {"Radio S": 1}, "efficiency": eff(scrap=0.5)})
    assert r.status == 201, r.body
    d = r.json()
    assert set(d["products"]) == {"Pyerite", "Isogen"}
    assert qty(d, "Pyerite") == 4
    assert qty(d, "Isogen") == 1


def test_rounding_happens_after_aggregation(server):
    d = reprocess(server, {"items": {"Radio S": 10},
                           "efficiency": eff(scrap=0.5)}).json()
    assert qty(d, "Pyerite") == 40
    assert qty(d, "Isogen") == 15
    assert qty(d, "Nocxium") == 5
    assert qty(d, "Zydrine") == 5


def test_response_shape(server):
    r = reprocess(server, {"items": {"Radio S": 1}, "efficiency": eff()})
    assert r.status == 201, r.body
    d = r.json()
    for section in ("inputs", "outputs"):
        assert set(d[section]) >= {"volume", "buy", "sell", "buy_5pct", "sell_5pct"}
    assert set(d["yields"]) >= {"ore", "gas", "scrap"}
    for p in d["products"].values():
        assert set(p) >= {"quantity", "volume", "buy", "sell"}
        assert isinstance(p["quantity"], int)


def test_partial_portions_are_leftovers_and_volumes(server):
    r = reprocess(server, {"items": {"Veldspar": 250}, "efficiency": eff()})
    assert r.status == 201, r.body
    d = r.json()
    # 2 portions -> 800 Tritanium * 0.9063 = 725.04 -> 725; 50 Veldspar left over
    assert qty(d, "Tritanium") == 725
    assert qty(d, "Veldspar") == 50
    assert d["products"]["Tritanium"]["volume"] == pytest.approx(7.25)
    assert d["products"]["Veldspar"]["volume"] == pytest.approx(5.0)
    assert d["inputs"]["volume"] == pytest.approx(25.0)
    assert d["outputs"]["volume"] == pytest.approx(12.25)


def test_volumes_are_rounded_to_two_decimals(server):
    d = reprocess(server, {"items": {"Compressed Veldspar": 1234},
                           "efficiency": eff()}).json()
    # 12 portions -> 4800 * 0.9063 = 4350.24 -> 4350 Tritanium; 34 left over
    assert qty(d, "Tritanium") == 4350
    assert qty(d, "Compressed Veldspar") == 34
    assert d["inputs"]["volume"] == pytest.approx(1.23, abs=1e-9)
    assert d["outputs"]["volume"] == pytest.approx(43.53, abs=1e-9)
    assert d["products"]["Compressed Veldspar"]["volume"] == pytest.approx(0.03, abs=1e-9)


def test_less_than_one_portion_is_unchanged(server):
    d = reprocess(server, {"items": {"Veldspar": 99}, "efficiency": eff()}).json()
    assert set(d["products"]) == {"Veldspar"}
    assert qty(d, "Veldspar") == 99


def test_non_reprocessable_item_is_unchanged(server):
    d = reprocess(server, {"items": {"Tritanium": 500, "Radio S": 1},
                           "efficiency": eff(scrap=0.5)}).json()
    assert qty(d, "Tritanium") == 500
    assert qty(d, "Pyerite") == 4


def test_ore_efficiency_applies_to_ore(server):
    d = reprocess(server, {"items": {"Veldspar": 100},
                           "efficiency": eff(ore=0.5, gas=1.0, scrap=1.0)}).json()
    assert qty(d, "Tritanium") == 200
    assert_yield(d["yields"]["ore"], 0.5)


def test_ore_efficiency_applies_to_ice(server):
    d = reprocess(server, {"items": {"Blue Ice": 10},
                           "efficiency": eff(ore=0.5, gas=1.0, scrap=1.0)}).json()
    assert qty(d, "Heavy Water") == 345
    assert qty(d, "Liquid Ozone") == 175
    assert qty(d, "Strontium Clathrates") == 5
    assert qty(d, "Oxygen Isotopes") == 2070


def test_gas_efficiency_applies_to_compressed_gas(server):
    d = reprocess(server, {"items": {"Compressed Fullerite-C28": 100},
                           "efficiency": eff(ore=1.0, gas=0.5, scrap=1.0)}).json()
    assert qty(d, "Fullerite-C28") == 50
    assert_yield(d["yields"]["gas"], 0.5)


def test_scrap_efficiency_applies_to_modules(server):
    d = reprocess(server, {"items": {"Radio S": 10},
                           "efficiency": eff(ore=1.0, gas=1.0, scrap=0.5)}).json()
    assert qty(d, "Pyerite") == 40
    assert_yield(d["yields"]["scrap"], 0.5)


def test_default_efficiencies(server):
    d = reprocess(server, {"items": {"Veldspar": 100, "Radio S": 10,
                                     "Compressed Fullerite-C28": 100}}).json()
    assert qty(d, "Tritanium") == 362      # 400 * 0.9063 = 362.52
    assert qty(d, "Pyerite") == 44         # 80 * 0.55
    assert qty(d, "Fullerite-C28") == 95   # 100 * 0.95


def test_ship_uses_packaged_volume(server):
    d = reprocess(server, {"items": {"Rifter": 1}, "efficiency": eff()}).json()
    assert d["inputs"]["volume"] == pytest.approx(2500.0)
    assert qty(d, "Tritanium") == 7333
    assert qty(d, "Pyerite") == 1833
    assert qty(d, "Mexallon") == 733
    assert d["outputs"]["volume"] == pytest.approx(98.99)


# ---------------------------------------------------------------- drill down
def test_without_drill_down_components_remain(server):
    d = reprocess(server, {"items": {"Light Neutron Blaster II": 10},
                           "efficiency": eff()}).json()
    assert qty(d, "Particle Accelerator Unit") == 49
    assert "Hypersynaptic Fibers" not in d["products"]
    assert qty(d, "Morphite") == 33


def test_drill_down_spec_example(server):
    r = reprocess(server, {"items": {"Light Neutron Blaster II": 10},
                           "efficiency": eff(), "drill_down": True})
    assert r.status == 201, r.body
    d = r.json()
    assert "Particle Accelerator Unit" not in d["products"]
    assert qty(d, "Hypersynaptic Fibers") == 26
    assert qty(d, "Morphite") == 33
    assert qty(d, "Robotics") == 5


def test_drill_down_false_explicit(server):
    d = reprocess(server, {"items": {"Light Neutron Blaster II": 10},
                           "efficiency": eff(), "drill_down": False}).json()
    assert qty(d, "Particle Accelerator Unit") == 49


# -------------------------------------------------------------------- errors
def test_unknown_items_404_sorted(server):
    r = reprocess(server, {"items": {"Zzz Not An Item": 1, "Radio S": 1,
                                     "Aaa Bogus": 2}, "efficiency": eff()})
    assert r.status == 404
    d = r.json()
    assert d["error"] == "UNKNOWN_ITEMS"
    assert d["details"] == ["Aaa Bogus", "Zzz Not An Item"]


@pytest.mark.parametrize("bad", [0, -3, 1.5, "10"])
def test_non_positive_integer_quantity_rejected(server, bad):
    r = reprocess(server, {"items": {"Radio S": bad}, "efficiency": eff()})
    assert 400 <= r.status < 500


def test_bad_api_key_401(server):
    r = reprocess(server, {"items": {"Radio S": 1}}, key="not-a-real-key")
    assert r.status == 401
    assert r.json()["code"] == "BAD_API_KEY"


# ------------------------------------------------------------------- pricing
def test_pricing_null_without_market_data(server):
    d = reprocess(server, {"items": {"Radio S": 2}, "efficiency": eff(scrap=0.5),
                           "market": "Jita"}).json()
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert d[section][k] is None
    for p in d["products"].values():
        assert p["buy"] is None and p["sell"] is None


def _price_rows():
    return [
        order(1, RADIO_S, False, 100.0, 1000),
        order(2, RADIO_S, True, 80.0, 1000),
        order(3, PYERITE, False, 10.0, 1000),
        order(4, PYERITE, True, 8.0, 1000),
        order(5, ISOGEN, False, 50.0, 1000),
        order(6, ISOGEN, True, 40.0, 1000),
    ]


def _amarr_rows():
    kw = dict(location_id=AMARR_STATION, system_id=AMARR_SYSTEM)
    return [
        order(101, RADIO_S, False, 300.0, 1000, **kw),
        order(102, RADIO_S, True, 200.0, 1000, **kw),
        order(103, PYERITE, False, 20.0, 1000, **kw),
        order(104, PYERITE, True, 15.0, 1000, **kw),
        order(105, ISOGEN, False, 70.0, 1000, **kw),
        order(106, ISOGEN, True, 60.0, 1000, **kw),
    ]


@pytest.fixture
def priced_server(server):
    assert server.upload_orders(_price_rows(), market="jita").status == 200
    assert server.upload_orders(_amarr_rows(), market="amarr").status == 200
    return server


def test_pricing_null_when_market_null(priced_server):
    d = reprocess(priced_server, {"items": {"Radio S": 2},
                                  "efficiency": eff(scrap=0.5),
                                  "market": None}).json()
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert d[section][k] is None
    for p in d["products"].values():
        assert p["buy"] is None and p["sell"] is None
    assert qty(d, "Pyerite") == 8


def test_pricing_values_jita(priced_server):
    r = reprocess(priced_server, {"items": {"Radio S": 2},
                                  "efficiency": eff(scrap=0.5),
                                  "market": "Jita"})
    assert r.status == 201, r.body
    d = r.json()
    # outputs: 8 Pyerite + 3 Isogen
    assert qty(d, "Pyerite") == 8 and qty(d, "Isogen") == 3
    assert d["inputs"]["sell"] == pytest.approx(200.0)
    assert d["inputs"]["buy"] == pytest.approx(160.0)
    assert d["inputs"]["sell_5pct"] == pytest.approx(200.0)
    assert d["inputs"]["buy_5pct"] == pytest.approx(160.0)
    assert d["outputs"]["sell"] == pytest.approx(8 * 10.0 + 3 * 50.0)
    assert d["outputs"]["buy"] == pytest.approx(8 * 8.0 + 3 * 40.0)
    assert d["outputs"]["sell_5pct"] == pytest.approx(230.0)
    assert d["outputs"]["buy_5pct"] == pytest.approx(184.0)
    for p in d["products"].values():
        assert p["buy"] is not None and p["sell"] is not None


def test_pricing_uses_selected_hub(priced_server):
    d = reprocess(priced_server, {"items": {"Radio S": 2},
                                  "efficiency": eff(scrap=0.5),
                                  "market": "Amarr"}).json()
    assert d["inputs"]["sell"] == pytest.approx(600.0)
    assert d["inputs"]["buy"] == pytest.approx(400.0)
    assert d["outputs"]["sell"] == pytest.approx(8 * 20.0 + 3 * 70.0)
    assert d["outputs"]["buy"] == pytest.approx(8 * 15.0 + 3 * 60.0)


# -------------------------------------------------------------------- config
def test_config_empty_body_returns_key(server):
    r = post_json(server, "/v1/config", {})
    assert r.status == 201, r.body
    assert isinstance(r.json()["key"], str)


def test_config_default_key_lowest_yields(server):
    key = make_key(server, {})
    r = reprocess(server, {"items": {"Veldspar": 100, "Radio S": 1,
                                     "Compressed Fullerite-C28": 100}}, key=key)
    assert r.status == 201, r.body
    d = r.json()
    assert qty(d, "Tritanium") == 200       # 50%
    assert qty(d, "Pyerite") == 4           # scrap 50%
    assert qty(d, "Isogen") == 1
    assert qty(d, "Fullerite-C28") == 50    # gas 50%
    assert_yield(d["yields"]["ore"], 0.5)
    assert_yield(d["yields"]["gas"], 0.5)
    assert_yield(d["yields"]["scrap"], 0.5)


def test_api_key_overrides_efficiency(server):
    key = make_key(server, {})
    d = reprocess(server, {"items": {"Veldspar": 100},
                           "efficiency": eff(ore=1.0)}, key=key).json()
    assert qty(d, "Tritanium") == 200


def test_config_max_ore_yield(server):
    key = make_key(server, {
        "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
        "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5,
                   "Simple Ore Processing": 5},
        "implant": "RX-804",
    })
    # 53 * 1.12 * 1.055 * 1.15 * 1.1 * 1.1 * 1.04 = 90.628 -> 90.63%
    d = reprocess(server, {"items": {"Veldspar": 10000}}, key=key).json()
    assert qty(d, "Tritanium") == 36252
    assert_yield(d["yields"]["ore"], 0.9063)


def test_config_skills_without_ore_specific_skill(server):
    key = make_key(server, {"skills": {"Reprocessing": 5,
                                       "Reprocessing Efficiency": 5}})
    # 50 * 1.15 * 1.10 = 63.25%
    d = reprocess(server, {"items": {"Veldspar": 1000}}, key=key).json()
    assert qty(d, "Tritanium") == 2530


def test_config_ore_specific_skill_only_applies_to_its_ore(server):
    key = make_key(server, {"skills": {"Reprocessing": 5,
                                       "Reprocessing Efficiency": 5,
                                       "Simple Ore Processing": 5}})
    # Veldspar alone: 63.25 * 1.1 = 69.575 -> 69.58%
    d = reprocess(server, {"items": {"Veldspar": 1000}}, key=key).json()
    assert qty(d, "Tritanium") == 2783
    assert_yield(d["yields"]["ore"], 0.6958)


def test_config_mixed_ores_use_lowest_ore_yield(server):
    # Corrected in QA round 2 (see test_qa_round2.py): QA's
    # reprocess_with_config expects one ore multiplier per request -- the
    # lowest one, reported in yields.ore -- applied to every ore item.
    # Spodumain (Complex Ore Processing, untrained) gives 63.25%, so Veldspar
    # is reprocessed at 63.25% as well instead of 69.58%.
    key = make_key(server, {"skills": {"Reprocessing": 5,
                                       "Reprocessing Efficiency": 5,
                                       "Simple Ore Processing": 5}})
    d = reprocess(server, {"items": {"Veldspar": 1000, "Spodumain": 100}},
                  key=key).json()
    assert qty(d, "Tritanium") == 2530 + 30360
    assert qty(d, "Isogen") == 632
    assert_yield(d["yields"]["ore"], 0.6325)


def test_config_scrap_skill_caps_at_55(server):
    key = make_key(server, {
        "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
        "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5,
                   "Scrapmetal Processing": 5},
        "implant": "RX-804",
    })
    d = reprocess(server, {"items": {"Radio S": 10}}, key=key).json()
    assert qty(d, "Pyerite") == 44   # 80 * 0.55
    assert_yield(d["yields"]["scrap"], 0.55)


def test_config_drill_down_uses_key(server):
    key = make_key(server, {})
    d = reprocess(server, {"items": {"Light Neutron Blaster II": 10},
                           "drill_down": True}, key=key).json()
    # 90 PAU * 0.5 = 45 PAU -> 45 * 0.5 = 22 Hypersynaptic Fibers
    assert qty(d, "Hypersynaptic Fibers") == 22
    assert "Particle Accelerator Unit" not in d["products"]


def test_config_key_is_reusable(server):
    key = make_key(server, {})
    for _ in range(2):
        r = reprocess(server, {"items": {"Veldspar": 100}}, key=key)
        assert r.status == 201
        assert qty(r.json(), "Tritanium") == 200


def test_config_null_fields_use_defaults(server):
    key = make_key(server, {"structure": None, "skills": None, "implant": None})
    d = reprocess(server, {"items": {"Veldspar": 100}}, key=key).json()
    assert qty(d, "Tritanium") == 200


@pytest.mark.parametrize("payload,parts", [
    ({"structure": {"type": "castle"}}, ("structure", "type")),
    ({"structure": {"type": "citadel", "rig": "t3"}}, ("structure", "rig")),
    ({"structure": {"security": "wormhole"}}, ("structure", "security")),
    ({"implant": "RX-999"}, ("implant",)),
    ({"structure": {"type": "npc_station", "rig": "t1"}}, ("rig",)),
    ({"skills": {"Reprocessing": 6}}, ("skills",)),
])
def test_config_invalid_values(server, payload, parts):
    r = post_json(server, "/v1/config", payload)
    assert r.status == 404, r.body
    d = r.json()
    assert d["code"] == "INVALID_VALUE"
    for p in parts:
        assert p in d["path"]
    assert isinstance(d["message"], str) and d["message"]
