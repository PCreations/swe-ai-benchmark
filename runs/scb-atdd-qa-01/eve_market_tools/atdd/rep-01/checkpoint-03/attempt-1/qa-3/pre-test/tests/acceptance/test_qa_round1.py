"""Acceptance tests reproducing QA round 1 findings."""
import pytest

from conftest import (
    DOMAIN, FORGE, JITA_STATION, PERIMETER_SYSTEM, PLEX, TRITANIUM, order,
)

STRUCTURE_ID = 1035466617946
STRUCTURE_NAME = "Perimeter - Tranquility Trading Tower"
AMARR_STATION = 60008494
AMARR_SYSTEM = 30002187
VARGUR = 28665


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def _region_book():
    """Jita is the hub (most sell orders) but a Perimeter structure holds the
    region's best prices. Outliers are measured against the region's highest
    buy (1e7 -> cutoff 1e6) and lowest sell (1e6 -> cutoff 1e7)."""
    return [
        order(1, PLEX, 5_000_000.0, 10, False),
        order(2, PLEX, 6_000_000.0, 10, False),
        order(3, PLEX, 20_000_000.0, 10, False),  # > 10x region lowest sell
        order(4, PLEX, 4_000_000.0, 10, True),
        order(5, PLEX, 500_000.0, 10, True),  # < 10% region highest buy
        order(6, PLEX, 1_000_000.0, 10, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(7, PLEX, 10_000_000.0, 10, True, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]


def _load(server, rows, **params):
    status, _ = server.upload_stations([
        {"location_id": STRUCTURE_ID, "type": "Structure", "name": STRUCTURE_NAME},
    ])
    assert status == 200
    status, body = server.upload_prices(rows, **params)
    assert status == 200, body


# QA: "get market stats", "domain stats", "placid stats", "hubs", "rhea orders"
def test_region_overview_excludes_outliers_vs_region_best_prices(server):
    _load(server, _region_book())
    status, body = server.get(f"/v1/market/{FORGE}")
    assert status == 200, body
    assert body["sell_orders"] == 3
    assert body["buy_orders"] == 2
    # sells 10*5e6 + 10*6e6 + 10*1e6 = 1.2e8
    assert body["sell_value"] == approx(0.12)
    # buys 10*4e6 + 10*1e7 = 1.4e8
    assert body["buy_value"] == approx(0.14)
    assert body["unique_items"] == 1


def test_region_hubs_exclude_outliers_vs_region_best_prices(server):
    _load(server, _region_book())
    status, body = server.get(f"/v1/market/{FORGE}", params={"hubs": 2})
    assert status == 200, body
    hubs = body["hubs"]
    assert [h["station"] for h in hubs] == [
        "Jita IV - Moon 4 - Caldari Navy Assembly Plant", STRUCTURE_NAME]
    assert [h["orders"] for h in hubs] == [2, 1]
    assert hubs[0]["sell_value"] == approx(0.11)
    assert hubs[1]["sell_value"] == approx(0.01)


# QA: "get market stats with type ids"
def test_region_type_ids_counts_exclude_outliers(server):
    _load(server, _region_book())
    status, body = server.get(f"/v1/market/{FORGE}", params={"type_ids": str(PLEX)})
    assert status == 200, body
    plex = body["types"]["PLEX"]
    # buy/sell/split come from the hub (Jita)
    assert plex["buy"] == approx(4_000_000.0)
    assert plex["sell"] == approx(5_000_000.0)
    assert plex["split"] == approx(4_500_000.0)
    assert plex["buy_orders"] == 2
    assert plex["sell_orders"] == 3
    assert body["sell_orders"] == 3
    assert body["buy_orders"] == 2


# QA: "tritanium"
def test_type_detail_thresholds_from_region_best_prices(server):
    rows = [
        order(1, TRITANIUM, 4.0, 1000, False),
        order(2, TRITANIUM, 4.5, 1000, False),
        order(3, TRITANIUM, 35.0, 100, False),  # > 10x region lowest (3.0)
        order(4, TRITANIUM, 3.5, 1000, True),
        order(5, TRITANIUM, 0.45, 1000, True),  # < 10% region highest (5.0)
        order(6, TRITANIUM, 3.0, 1000, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(7, TRITANIUM, 5.0, 1000, True, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]
    _load(server, rows)
    status, body = server.get(f"/v1/market/{FORGE}/{TRITANIUM}")
    assert status == 200, body
    assert body["sell_orders"] == 3
    assert body["buy_orders"] == 2
    assert body["sell_threshold"] == approx(30.0)
    assert body["buy_threshold"] == approx(0.5)
    assert body["sell"] == approx(3.0)
    assert body["buy"] == approx(5.0)
    assert body["sell_volume"] == 3000
    assert body["buy_volume"] == 2000


# QA: "domain vargur" -> total_value is in billions
def test_type_detail_total_value_in_billions(server):
    rows = [
        order(1, VARGUR, 1_100_000_000.0, 10, False, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
        order(2, VARGUR, 1_200_000_000.0, 10, False, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
        order(3, VARGUR, 900_000_000.0, 5, True, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
    ]
    _load(server, rows)
    status, body = server.get(f"/v1/market/{DOMAIN}/{VARGUR}")
    assert status == 200, body
    assert body["name"] == "Vargur"
    # 20 units -> 5% = 1 unit @ 1.1e9; total = 1.1e9 * 20 = 22e9 -> 22.0
    assert body["sell_5pct"] == approx(1_100_000_000.0)
    assert body["sell_volume"] == 20
    assert body["total_value"] == approx(22.0)


# QA: "hub compare" -> only orders at the hub station count
def test_hub_compare_ignores_non_hub_orders_in_market_book(server):
    rows = [
        order(1, VARGUR, 1_100_000_000.0, 10, False),
        order(2, VARGUR, 940_700_000.0, 30, True),
        # In The Forge but not at the Jita station: must be ignored
        order(3, VARGUR, 1_000_000_000.0, 104, True, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(4, VARGUR, 1_050_000_000.0, 5, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]
    _load(server, rows, market="jita")
    status, body = server.get(f"/v1/hub-compare/{VARGUR}")
    assert status == 200, body
    assert body["jita_buy"] == approx(940_700_000.0)
    assert body["jita_buy_volume"] == 30
    assert body["jita_buy_5pct"] == approx(940_700_000.0)
    assert body["jita_sell"] == approx(1_100_000_000.0)
    assert body["jita_sell_volume"] == 10
    assert body["jita_sell_5pct"] == approx(1_100_000_000.0)
    assert body["jita_value"] == approx(11.0)
