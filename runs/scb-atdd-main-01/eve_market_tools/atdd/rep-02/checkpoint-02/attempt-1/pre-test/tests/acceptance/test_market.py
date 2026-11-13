"""GET /v1/market/{regionID} and GET /v1/market/{regionID}/{typeID}."""

import pytest

from conftest import (
    DOMAIN,
    PERIMETER_STRUCTURE_NAME,
    THE_FORGE,
    UNKNOWN_LOCATION,
)

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"


# ---------------------------------------------------------------- region stats
def test_region_overall_stats(loaded_server):
    status, body = loaded_server.get(f"/v1/market/{DOMAIN}")
    assert status == 200, body
    assert body["name"] == "Domain"
    # Outliers 203, 205, 304, 308 are excluded
    assert body["sell_orders"] == 6
    assert body["buy_orders"] == 5
    assert body["unique_items"] == 3
    # 7.5e9 + 1.23456789e9 (+ negligible Mexallon) -> 8.73 billion
    assert body["sell_value"] == pytest.approx(8.73, abs=1e-9)
    # 4.0e9 + 0.8e9 (+ negligible) -> 4.8 billion
    assert body["buy_value"] == pytest.approx(4.8, abs=1e-9)
    assert "types" not in body
    assert "hubs" not in body


def test_region_overall_stats_forge_name(loaded_server):
    status, body = loaded_server.get(f"/v1/market/{THE_FORGE}")
    assert status == 200, body
    assert body["name"] == "The Forge"
    assert body["buy_orders"] == 2
    assert body["unique_items"] == 3


def test_region_types_use_regional_hub(loaded_server):
    status, body = loaded_server.get(
        f"/v1/market/{THE_FORGE}", params={"type_ids": "34,35,36,37"}
    )
    assert status == 200, body
    types = body["types"]
    assert set(types) == {"Tritanium", "Pyerite", "Mexallon", "Isogen"}

    # Tritanium: hub (Jita) prices, not the cheaper Perimeter structure order
    trit = types["Tritanium"]
    assert trit["buy"] == pytest.approx(4.0)
    assert trit["sell"] == pytest.approx(5.0)
    assert trit["split"] == pytest.approx(4.5)

    pye = types["Pyerite"]
    assert pye["buy"] == pytest.approx(8.0)
    assert pye["sell"] == pytest.approx(10.0)
    assert pye["split"] == pytest.approx(9.0)
    assert pye["buy_orders"] == 1
    assert pye["sell_orders"] == 1

    # Mexallon only sold outside the hub -> no hub prices
    mex = types["Mexallon"]
    assert mex["buy"] is None
    assert mex["sell"] is None
    assert mex["split"] is None

    iso = types["Isogen"]
    assert iso["buy"] is None
    assert iso["sell"] is None
    assert iso["split"] is None
    assert iso["buy_orders"] == 0
    assert iso["sell_orders"] == 0

    # Base stats still present
    assert body["name"] == "The Forge"


def test_region_hubs(loaded_server):
    status, body = loaded_server.get(f"/v1/market/{THE_FORGE}", params={"hubs": 3})
    assert status == 200, body
    hubs = body["hubs"]
    assert [h["station"] for h in hubs] == [
        JITA_NAME,
        PERIMETER_STRUCTURE_NAME,
        str(UNKNOWN_LOCATION),
    ]
    # Jita non-outlier sells: Tritanium 5*1e9 + 6*5e8 = 8e9, Pyerite 10*2e8 = 2e9
    # -> 10.0 billion (all orders at the station count, as in the Domain stats).
    assert hubs[0]["sell_value"] == pytest.approx(10.0, abs=1e-9)
    assert hubs[1]["sell_value"] == pytest.approx(0.65, abs=1e-9)
    assert hubs[1]["orders"] == 2
    assert hubs[2]["sell_value"] == pytest.approx(0.11, abs=1e-9)
    assert hubs[2]["orders"] == 1


def test_region_hubs_limit(loaded_server):
    status, body = loaded_server.get(f"/v1/market/{THE_FORGE}", params={"hubs": 1})
    assert status == 200, body
    assert len(body["hubs"]) == 1
    assert body["hubs"][0]["station"] == JITA_NAME


def test_region_unknown_is_404(loaded_server):
    status, body = loaded_server.get("/v1/market/99999999")
    assert status == 404
    assert body["error"] == "UNKNOWN_ITEMS"
    assert body.get("details")


def test_region_unknown_type_ids_is_404(loaded_server):
    status, body = loaded_server.get(
        f"/v1/market/{THE_FORGE}", params={"type_ids": "34,999999999"}
    )
    assert status == 404
    assert body["error"] == "UNKNOWN_ITEMS"


# ---------------------------------------------------------------- type detail
def test_type_detail_stats(loaded_server):
    status, body = loaded_server.get(f"/v1/market/{DOMAIN}/36")
    assert status == 200, body
    assert body["name"] == "Mexallon"
    assert body["buy"] == pytest.approx(10.0)
    assert body["sell"] == pytest.approx(100.0)
    # buys: 100@10, 50@9, 350@8 -> 5% of 500 = 25 units all @ 10
    assert body["buy_5pct"] == pytest.approx(10.0, abs=0.01)
    # sells: 10@100, 10@110, 380@120 -> 5% of 400 = 20 units -> 105
    assert body["sell_5pct"] == pytest.approx(105.0, abs=0.01)
    assert body["buy_orders"] == 3
    assert body["sell_orders"] == 3
    assert body["buy_threshold"] == pytest.approx(1.0, abs=0.01)
    assert body["sell_threshold"] == pytest.approx(1000.0, abs=0.01)
    assert body["buy_volume"] == 500
    assert body["sell_volume"] == 400
    assert body["total_value"] == pytest.approx(42000.0, abs=0.01)


def test_type_detail_tritanium(loaded_server):
    status, body = loaded_server.get(f"/v1/market/{DOMAIN}/34")
    assert status == 200, body
    assert body["name"] == "Tritanium"
    assert body["sell"] == pytest.approx(5.0)
    assert body["buy"] == pytest.approx(4.0)
    assert body["sell_orders"] == 2
    assert body["buy_orders"] == 1
    assert body["sell_volume"] == 1_500_000_000
    assert body["buy_volume"] == 1_000_000_000
    assert body["sell_threshold"] == pytest.approx(50.0, abs=0.01)
    assert body["buy_threshold"] == pytest.approx(0.4, abs=0.01)
    assert body["sell_5pct"] == pytest.approx(5.0, abs=0.01)
    assert body["buy_5pct"] == pytest.approx(4.0, abs=0.01)


def test_type_detail_unknown_type_is_404(loaded_server):
    status, body = loaded_server.get(f"/v1/market/{DOMAIN}/999999999")
    assert status == 404
    assert body["error"] == "UNKNOWN_ITEMS"
    assert body.get("details")
