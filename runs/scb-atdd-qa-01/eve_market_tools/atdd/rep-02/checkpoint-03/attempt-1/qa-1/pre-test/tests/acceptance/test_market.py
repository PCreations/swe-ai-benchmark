"""GET /v1/market/{regionID} and /v1/market/{regionID}/{typeID}."""
import pytest

from conftest import (
    FORGE, JITA_STATION, PERIMETER_STATION, PERIMETER_SYSTEM, JITA_SYSTEM,
    order,
)

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
PERIMETER_NAME = "Perimeter VI - Ytiri Storage"
STRUCTURE_ID = 1035466617946


def _perim(oid, type_id, is_buy, price, vol):
    return order(oid, type_id, is_buy, price, vol,
                 location_id=PERIMETER_STATION, system_id=PERIMETER_SYSTEM)


# Region dataset (The Forge). Jita is the hub (most sell orders).
REGION_ROWS = [
    # Tritanium @ Jita
    order(1, 34, False, 1_000_000.0, 1000),     # 1.0 B
    order(2, 34, False, 2_000_000.0, 1000),     # 2.0 B
    order(3, 34, False, 50_000_000.0, 10),      # outlier (>10x lowest sell)
    order(4, 34, True, 900_000.0, 1000),        # 0.9 B
    order(5, 34, True, 50_000.0, 1000),         # outlier (<10% highest buy)
    # Pyerite @ Jita
    order(6, 35, False, 1_000_000.0, 500),      # 0.5 B
    order(7, 35, True, 800_000.0, 500),         # 0.4 B
    # Mexallon @ Jita only
    order(8, 36, False, 10.0, 100),
    order(9, 36, False, 12.0, 100),
    order(10, 36, True, 8.0, 100),
    # Perimeter
    _perim(11, 34, False, 1_500_000.0, 1000),   # 1.5 B
    _perim(12, 35, True, 500_000.0, 1000),      # 0.5 B
]


@pytest.fixture
def region_server(server):
    r = server.upload_orders(REGION_ROWS)
    assert r.status == 200, r.body
    return server


def test_region_overview(region_server):
    r = region_server.get("/v1/market/%d" % FORGE)
    assert r.status == 200, r.body
    d = r.json()
    assert d["name"] == "The Forge"
    assert d["sell_orders"] == 6
    assert d["buy_orders"] == 4
    assert d["sell_value"] == pytest.approx(5.0, abs=1e-9)
    assert d["buy_value"] == pytest.approx(1.8, abs=1e-9)
    assert d["unique_items"] == 3
    assert "types" not in d
    assert "hubs" not in d


def test_region_overview_with_types(region_server):
    r = region_server.get("/v1/market/%d" % FORGE, params={"type_ids": "36,34,37"})
    assert r.status == 200, r.body
    d = r.json()
    assert d["name"] == "The Forge"
    types = d["types"]
    mex = types["Mexallon"]
    assert mex["buy"] == pytest.approx(8.0)
    assert mex["sell"] == pytest.approx(10.0)
    assert mex["split"] == pytest.approx(9.0)
    assert mex["buy_orders"] == 1
    assert mex["sell_orders"] == 2
    trit = types["Tritanium"]
    assert trit["buy"] == pytest.approx(900_000.0)
    assert trit["sell"] == pytest.approx(1_000_000.0)
    assert trit["split"] == pytest.approx(950_000.0)
    iso = types["Isogen"]
    assert iso["buy"] is None
    assert iso["sell"] is None
    assert iso["split"] is None


def test_region_hubs_ordered_by_sell_orders(region_server):
    r = region_server.get("/v1/market/%d" % FORGE, params={"hubs": "2"})
    assert r.status == 200, r.body
    hubs = r.json()["hubs"]
    assert [h["station"] for h in hubs] == [JITA_NAME, PERIMETER_NAME]
    assert hubs[0]["sell_value"] == pytest.approx(3.5, abs=1e-9)
    assert hubs[1]["sell_value"] == pytest.approx(1.5, abs=1e-9)


def test_region_hubs_limit_and_order_counts(server):
    rows = [
        order(1, 34, False, 1_000_000.0, 1000),
        order(2, 34, False, 1_100_000.0, 1000),
        order(3, 35, False, 1_000_000.0, 2000),
        _perim(4, 34, False, 1_200_000.0, 1000),
    ]
    assert server.upload_orders(rows).status == 200
    r = server.get("/v1/market/%d" % FORGE, params={"hubs": "1"})
    assert r.status == 200, r.body
    hubs = r.json()["hubs"]
    assert len(hubs) == 1
    assert hubs[0]["station"] == JITA_NAME
    assert hubs[0]["orders"] == 3
    assert hubs[0]["sell_value"] == pytest.approx(4.1, abs=1e-9)

    r = server.get("/v1/market/%d" % FORGE, params={"hubs": "5"})
    hubs = r.json()["hubs"]
    assert [h["station"] for h in hubs] == [JITA_NAME, PERIMETER_NAME]
    assert hubs[1]["orders"] == 1
    assert hubs[1]["sell_value"] == pytest.approx(1.2, abs=1e-9)


def _structure_rows():
    s = lambda oid, price: order(oid, 34, False, price, 1000,
                                 location_id=STRUCTURE_ID, system_id=JITA_SYSTEM)
    return [
        s(1, 1_000_000.0), s(2, 1_000_000.0), s(3, 1_000_000.0),
        order(4, 34, False, 2_000_000.0, 1000),
    ]


def test_unknown_station_reported_by_location_id(server):
    assert server.upload_orders(_structure_rows()).status == 200
    r = server.get("/v1/market/%d" % FORGE, params={"hubs": "2"})
    assert r.status == 200, r.body
    hubs = r.json()["hubs"]
    assert hubs[0]["station"] == str(STRUCTURE_ID)
    assert hubs[0]["sell_value"] == pytest.approx(3.0, abs=1e-9)
    assert hubs[1]["station"] == JITA_NAME


def test_uploaded_structure_name_is_used(server):
    r = server.upload_stations([
        {"location_id": STRUCTURE_ID, "type": "Structure",
         "name": "Jita - Test Keepstar"},
    ])
    assert r.status == 200, r.body
    assert server.upload_orders(_structure_rows()).status == 200
    r = server.get("/v1/market/%d" % FORGE, params={"hubs": "1"})
    assert r.status == 200, r.body
    assert r.json()["hubs"][0]["station"] == "Jita - Test Keepstar"


def test_hub_is_station_with_most_sell_orders(server):
    # structure has most sell orders -> its prices drive the type quote
    assert server.upload_orders(_structure_rows()).status == 200
    r = server.get("/v1/market/%d" % FORGE, params={"type_ids": "34"})
    assert r.status == 200, r.body
    assert r.json()["types"]["Tritanium"]["sell"] == pytest.approx(1_000_000.0)


def test_unknown_region_is_404(server):
    assert server.upload_orders(REGION_ROWS).status == 200
    r = server.get("/v1/market/99999999")
    assert r.status == 404
    body = r.json()
    assert body["error"] == "UNKNOWN_ITEMS"
    assert "details" in body


# ---------------------------------------------------------------- type detail

DETAIL_ROWS = [
    order(1, 34, False, 5_000_000.0, 40),
    order(2, 34, False, 6_000_000.0, 360),
    order(3, 34, False, 7_000_000.0, 600),
    order(4, 34, False, 100_000_000.0, 10),   # outlier > 50M
    order(5, 34, True, 4_000_000.0, 10),
    order(6, 34, True, 3_000_000.0, 190),
    order(7, 34, True, 2_000_000.0, 200),
    order(8, 34, True, 300_000.0, 50),        # outlier < 400k
]


def test_type_detail(server):
    assert server.upload_orders(DETAIL_ROWS).status == 200
    r = server.get("/v1/market/%d/34" % FORGE)
    assert r.status == 200, r.body
    d = r.json()
    assert d["name"] == "Tritanium"
    assert d["buy"] == pytest.approx(4_000_000.0)
    assert d["sell"] == pytest.approx(5_000_000.0)
    # buy: 5% of 400 = 20 units -> 10@4M + 10@3M
    assert d["buy_5pct"] == pytest.approx(3_500_000.0)
    # sell: 5% of 1000 = 50 units -> 40@5M + 10@6M
    assert d["sell_5pct"] == pytest.approx(5_200_000.0)
    assert d["buy_orders"] == 3
    assert d["sell_orders"] == 3
    assert d["buy_threshold"] == pytest.approx(400_000.0)
    assert d["sell_threshold"] == pytest.approx(50_000_000.0)
    assert d["buy_volume"] == 400
    assert d["sell_volume"] == 1000
    # total_value is reported in billions (QA round 1: 22.76 expected, not 22.76e9)
    assert d["total_value"] == pytest.approx(5.2, abs=1e-9)


def test_type_detail_5pct_within_single_order(server):
    # spec example: 100@10, 50@9, 350@8 -> 25 units all from best order
    rows = [
        order(1, 34, True, 10.0, 100),
        order(2, 34, True, 9.0, 50),
        order(3, 34, True, 8.0, 350),
        order(4, 34, False, 11.0, 100),
    ]
    assert server.upload_orders(rows).status == 200
    d = server.get("/v1/market/%d/34" % FORGE).json()
    assert d["buy_5pct"] == pytest.approx(10.0)
    assert d["buy_volume"] == 500
    assert d["sell_5pct"] == pytest.approx(11.0)


def test_type_detail_unknown_type_is_404(server):
    assert server.upload_orders(DETAIL_ROWS).status == 200
    r = server.get("/v1/market/%d/999999999" % FORGE)
    assert r.status == 404
    assert r.json()["error"] == "UNKNOWN_ITEMS"
