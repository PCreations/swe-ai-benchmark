"""POST /v1/reprocess and POST /v1/config."""

import json

import pytest

from conftest import JITA_STATION, JITA_SYSTEM, Server, order

PRICE_KEYS = ["buy", "sell", "buy_5pct", "sell_5pct"]


def post_json(srv, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return srv.request("POST", path, body=json.dumps(payload).encode("utf-8"), headers=h)


def reprocess(srv, payload, key=None):
    headers = {"X-API-Key": key} if key is not None else None
    return post_json(srv, "/v1/reprocess", payload, headers)


def make_key(srv, payload):
    status, body = post_json(srv, "/v1/config", payload)
    assert status == 201, body
    assert isinstance(body["key"], str) and body["key"]
    return body["key"]


def assert_yield(value, fraction):
    """Yields may be reported as a fraction (0.5) or as a percentage (50.0)."""
    assert value == pytest.approx(fraction, abs=1e-4) or value == pytest.approx(
        fraction * 100, abs=1e-2
    ), value


def qty(body):
    return {name: p["quantity"] for name, p in body["products"].items()}


@pytest.fixture(scope="module")
def priced_server():
    srv = Server().start()
    try:
        J, JS = JITA_STATION, JITA_SYSTEM
        rows = [
            order(1, 1230, 20.0, 1000, False, J, JS),  # Veldspar sell
            order(2, 1230, 15.0, 1000, True, J, JS),  # Veldspar buy
            order(3, 34, 5.0, 100000, False, J, JS),  # Tritanium sell
            order(4, 34, 4.0, 100000, True, J, JS),  # Tritanium buy
        ]
        status, body = srv.upload_prices(rows, market="jita")
        assert status == 200, body
        yield srv
    finally:
        srv.stop()


# ----------------------------------------------------------------- efficiency mode
def test_radio_s_at_half_scrap(fresh_server):
    status, body = reprocess(
        fresh_server, {"items": {"Radio S": 1}, "efficiency": {"scrap": 0.5}}
    )
    assert status == 201, body
    assert qty(body) == {"Pyerite": 4, "Isogen": 1}
    assert body["products"]["Pyerite"]["volume"] == pytest.approx(0.04)
    assert body["products"]["Isogen"]["volume"] == pytest.approx(0.01)
    assert body["inputs"]["volume"] == pytest.approx(1.0)
    assert body["outputs"]["volume"] == pytest.approx(0.05)


def test_rounding_after_aggregating_portions(fresh_server):
    status, body = reprocess(
        fresh_server, {"items": {"Radio S": 3}, "efficiency": {"scrap": 0.5}}
    )
    assert status == 201, body
    # 24 pyerite, 9 isogen, 3 nocxium, 3 zydrine -> * 0.5 -> floor
    assert qty(body) == {"Pyerite": 12, "Isogen": 4, "Nocxium": 1, "Zydrine": 1}


def test_ore_default_efficiency_with_leftover_portion(fresh_server):
    status, body = reprocess(fresh_server, {"items": {"Veldspar": 250}})
    assert status == 201, body
    # 2 portions of 100 -> 800 * 0.9063 = 725.04; 50 leftover
    assert qty(body) == {"Tritanium": 725, "Veldspar": 50}
    assert body["products"]["Tritanium"]["volume"] == pytest.approx(7.25)
    assert body["products"]["Veldspar"]["volume"] == pytest.approx(5.0)
    assert body["inputs"]["volume"] == pytest.approx(25.0)
    assert body["outputs"]["volume"] == pytest.approx(12.25)
    assert_yield(body["yields"]["ore"], 0.9063)
    assert_yield(body["yields"]["gas"], 0.95)
    assert_yield(body["yields"]["scrap"], 0.55)


def test_below_one_portion_is_unchanged(fresh_server):
    status, body = reprocess(fresh_server, {"items": {"Veldspar": 99}})
    assert status == 201, body
    assert qty(body) == {"Veldspar": 99}
    assert body["outputs"]["volume"] == pytest.approx(9.9)


def test_category_efficiency_mapping(fresh_server):
    status, body = reprocess(
        fresh_server,
        {
            "items": {"Compressed Fullerite-C50": 10, "Veldspar": 100, "Radio S": 10},
            "efficiency": {"ore": 0.5, "gas": 0.75, "scrap": 0.25},
        },
    )
    assert status == 201, body
    q = qty(body)
    assert q["Fullerite-C50"] == 7  # gas 10 * 0.75
    assert q["Tritanium"] == 200  # ore 400 * 0.5
    assert q["Pyerite"] == 20  # scrap 80 * 0.25
    assert q["Isogen"] == 7  # scrap 30 * 0.25 = 7.5
    assert "Compressed Fullerite-C50" not in q
    assert "Veldspar" not in q
    assert "Radio S" not in q
    assert_yield(body["yields"]["ore"], 0.5)
    assert_yield(body["yields"]["gas"], 0.75)
    assert_yield(body["yields"]["scrap"], 0.25)


def test_ice_uses_ore_efficiency(fresh_server):
    status, body = reprocess(
        fresh_server,
        {"items": {"Clear Icicle": 1}, "efficiency": {"ore": 0.5, "scrap": 0.1}},
    )
    assert status == 201, body
    # 69 heavy water, 35 liquid ozone, 414 helium, 1 strontium
    assert qty(body) == {
        "Heavy Water": 34,
        "Liquid Ozone": 17,
        "Helium Isotopes": 207,
    }
    assert body["inputs"]["volume"] == pytest.approx(1000.0)


def test_non_reprocessable_item_unchanged(fresh_server):
    status, body = reprocess(fresh_server, {"items": {"Tritanium": 1234}})
    assert status == 201, body
    assert qty(body) == {"Tritanium": 1234}
    assert body["products"]["Tritanium"]["volume"] == pytest.approx(12.34)
    assert body["inputs"]["volume"] == pytest.approx(12.34)
    assert body["outputs"]["volume"] == pytest.approx(12.34)


def test_ship_uses_packaged_volume(fresh_server):
    status, body = reprocess(
        fresh_server, {"items": {"Rifter": 2}, "efficiency": {"scrap": 0.5}}
    )
    assert status == 201, body
    assert body["inputs"]["volume"] == pytest.approx(5000.0)
    assert qty(body) == {"Tritanium": 13333, "Pyerite": 3333, "Mexallon": 1333}


def test_no_drill_down_by_default(fresh_server):
    status, body = reprocess(fresh_server, {"items": {"Light Neutron Blaster II": 10}})
    assert status == 201, body
    q = qty(body)
    assert q["Particle Accelerator Unit"] == 49
    assert q["Robotics"] == 5
    assert "Hypersynaptic Fibers" not in q
    assert body["inputs"]["volume"] == pytest.approx(50.0)


def test_drill_down(fresh_server):
    status, body = reprocess(
        fresh_server,
        {"items": {"Light Neutron Blaster II": 10}, "drill_down": True},
    )
    assert status == 201, body
    assert qty(body) == {
        "Tritanium": 8778,
        "Pyerite": 3795,
        "Mexallon": 792,
        "Robotics": 5,
        "Morphite": 33,
        "Crystalline Carbonide": 835,
        "Fullerides": 296,
        "Hypersynaptic Fibers": 26,
    }
    assert body["products"]["Hypersynaptic Fibers"]["volume"] == pytest.approx(15.6)
    assert body["inputs"]["volume"] == pytest.approx(50.0)
    assert body["outputs"]["volume"] == pytest.approx(217.33)


def test_volumes_two_decimals(fresh_server):
    status, body = reprocess(fresh_server, {"items": {"Veldspar": 250}})
    assert status == 201, body
    for v in [body["inputs"]["volume"], body["outputs"]["volume"]] + [
        p["volume"] for p in body["products"].values()
    ]:
        assert round(v, 2) == v


# ----------------------------------------------------------------- errors
def test_unknown_items_404_sorted(fresh_server):
    status, body = reprocess(
        fresh_server,
        {"items": {"Zzz Not An Item": 1, "Veldspar": 100, "Aaa Bogus": 2}},
    )
    assert status == 404, body
    assert body["error"] == "UNKNOWN_ITEMS"
    assert body["details"] == ["Aaa Bogus", "Zzz Not An Item"]


@pytest.mark.parametrize("bad", [0, -5, 1.5, "10"])
def test_quantity_must_be_positive_integer(fresh_server, bad):
    status, _ = reprocess(fresh_server, {"items": {"Veldspar": bad}})
    assert 400 <= status < 500


def test_bad_api_key_401(fresh_server):
    status, body = reprocess(
        fresh_server, {"items": {"Veldspar": 100}}, key="definitely-not-a-key"
    )
    assert status == 401, body
    assert body["code"] == "BAD_API_KEY"


# ----------------------------------------------------------------- pricing
def test_pricing_null_without_market(priced_server):
    for extra in ({}, {"market": None}):
        payload = {"items": {"Veldspar": 250}, "efficiency": {"ore": 0.5}}
        payload.update(extra)
        status, body = reprocess(priced_server, payload)
        assert status == 201, body
        for section in ("inputs", "outputs"):
            for k in PRICE_KEYS:
                assert body[section][k] is None
        for p in body["products"].values():
            assert p["buy"] is None and p["sell"] is None


def test_pricing_null_without_market_data(fresh_server):
    status, body = reprocess(
        fresh_server, {"items": {"Veldspar": 250}, "market": "Jita"}
    )
    assert status == 201, body
    for section in ("inputs", "outputs"):
        for k in PRICE_KEYS:
            assert body[section][k] is None
    for p in body["products"].values():
        assert p["buy"] is None and p["sell"] is None


def test_pricing_with_hub_prices(priced_server):
    status, body = reprocess(
        priced_server,
        {"items": {"Veldspar": 250}, "efficiency": {"ore": 0.5}, "market": "Jita"},
    )
    assert status == 201, body
    assert qty(body) == {"Tritanium": 400, "Veldspar": 50}
    inp, out = body["inputs"], body["outputs"]
    assert inp["buy"] == pytest.approx(3750.0)
    assert inp["sell"] == pytest.approx(5000.0)
    assert inp["buy_5pct"] == pytest.approx(3750.0)
    assert inp["sell_5pct"] == pytest.approx(5000.0)
    assert out["buy"] == pytest.approx(2350.0)
    assert out["sell"] == pytest.approx(3000.0)
    assert out["buy_5pct"] == pytest.approx(2350.0)
    assert out["sell_5pct"] == pytest.approx(3000.0)
    assert inp["volume"] == pytest.approx(25.0)
    assert out["volume"] == pytest.approx(9.0)
    tri = body["products"]["Tritanium"]
    assert tri["buy"] == pytest.approx(1600.0)
    assert tri["sell"] == pytest.approx(2000.0)


# ----------------------------------------------------------------- config
def test_config_defaults_returns_201_key(fresh_server):
    status, body = post_json(fresh_server, "/v1/config", {})
    assert status == 201, body
    assert isinstance(body["key"], str) and body["key"]


def test_config_nulls_allowed(fresh_server):
    status, body = post_json(
        fresh_server,
        "/v1/config",
        {"structure": None, "skills": None, "implant": None},
    )
    assert status == 201, body
    assert body["key"]


@pytest.mark.parametrize(
    "payload,needle",
    [
        ({"structure": {"type": "space_castle"}}, "type"),
        ({"structure": {"type": "citadel", "rig": "t3"}}, "rig"),
        ({"structure": {"security": "wormhole"}}, "security"),
        ({"implant": "RX-999"}, "implant"),
        ({"structure": {"type": "npc_station", "rig": "t1"}}, "rig"),
    ],
)
def test_config_invalid_values(fresh_server, payload, needle):
    status, body = post_json(fresh_server, "/v1/config", payload)
    assert status == 404, body
    assert body["code"] == "INVALID_VALUE"
    assert needle in body["path"]
    assert isinstance(body["message"], str) and body["message"]


def test_key_default_config_yields(fresh_server):
    key = make_key(fresh_server, {})
    status, body = reprocess(
        fresh_server,
        {
            "items": {"Veldspar": 100, "Radio S": 10, "Compressed Fullerite-C50": 10},
            # Efficiency is ignored when a key is used
            "efficiency": {"ore": 1.0, "gas": 1.0, "scrap": 1.0},
        },
        key=key,
    )
    assert status == 201, body
    q = qty(body)
    assert q["Tritanium"] == 200  # 400 * 0.50
    assert q["Pyerite"] == 40  # 80 * 0.50
    assert q["Isogen"] == 15
    assert q["Fullerite-C50"] == 5
    assert_yield(body["yields"]["ore"], 0.50)
    assert_yield(body["yields"]["scrap"], 0.50)
    assert_yield(body["yields"]["gas"], 0.50)


def test_key_scrap_uses_scrapmetal_skill(fresh_server):
    key = make_key(
        fresh_server,
        {
            "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
            "skills": {"Scrapmetal Processing": 5, "Reprocessing": 5},
            "implant": "RX-804",
        },
    )
    status, body = reprocess(fresh_server, {"items": {"Radio S": 10}}, key=key)
    assert status == 201, body
    assert qty(body) == {"Pyerite": 44, "Isogen": 16, "Nocxium": 5, "Zydrine": 5}
    assert_yield(body["yields"]["scrap"], 0.55)


def test_key_max_ore_yield(fresh_server):
    key = make_key(
        fresh_server,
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
    status, body = reprocess(fresh_server, {"items": {"Veldspar": 1000}}, key=key)
    assert status == 201, body
    # 4000 * 90.63% = 3625.2
    assert qty(body) == {"Tritanium": 3625}
    assert_yield(body["yields"]["ore"], 0.9063)


def test_key_mixed_config_and_processing_skill(fresh_server):
    key = make_key(
        fresh_server,
        {
            "structure": {"type": "citadel", "rig": "t1", "security": "lowsec"},
            "skills": {
                "Reprocessing": 3,
                "Reprocessing Efficiency": 2,
                "Simple Ore Processing": 4,
            },
            "implant": "RX-802",
        },
    )
    # Veldspar: 51*1.06*1.09*1.04*1.08*1.02 = 67.5087 -> 67.51%
    # (RX-802 is Im=0.02 per the spec; the original expectations of 66.85% /
    # 61.90% only hold with Im=0.01 and contradicted the formula above.)
    status, body = reprocess(fresh_server, {"items": {"Veldspar": 350}}, key=key)
    assert status == 201, body
    assert qty(body) == {"Tritanium": 810, "Veldspar": 50}  # 1200 * 0.6751
    assert_yield(body["yields"]["ore"], 0.6751)

    # Ice uses Ice Processing (not trained):
    # 51*1.06*1.09*1.04*1.02 = 62.508 -> 62.51%; lowest ore yield reported
    status, body = reprocess(
        fresh_server, {"items": {"Veldspar": 100, "Clear Icicle": 1}}, key=key
    )
    assert status == 201, body
    q = qty(body)
    assert q["Tritanium"] == 270  # 400 * 0.6751 = 270.04
    assert q["Heavy Water"] == 43  # 69 * 0.6251 = 43.13
    assert q["Liquid Ozone"] == 21  # 35 * 0.6251 = 21.88
    assert q["Helium Isotopes"] == 258  # 414 * 0.6251 = 258.79
    assert "Strontium Clathrates" not in q
    assert_yield(body["yields"]["ore"], 0.6251)


def test_key_drill_down_uses_key_scrap(fresh_server):
    key = make_key(fresh_server, {})
    status, body = reprocess(
        fresh_server,
        {"items": {"Light Neutron Blaster II": 10}, "drill_down": True},
        key=key,
    )
    assert status == 201, body
    q = qty(body)
    # 90 PAU * 0.5 = 45 PAU -> 45 fibers * 0.5 = 22.5
    assert q["Hypersynaptic Fibers"] == 22
    assert "Particle Accelerator Unit" not in q
    assert q["Robotics"] == 5
