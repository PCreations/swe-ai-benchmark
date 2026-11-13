"""Ingestion behaviour. Each test uses its own region/station so that a shared
server can be used without any dependence on test order."""

import gzip

import pytest

from conftest import (
    DODIXIE_STATION,
    DODIXIE_SYSTEM,
    HEIMATAR,
    HEK_STATION,
    HEK_SYSTEM,
    METROPOLIS,
    PRICE_COLUMNS,
    RENS_STATION,
    RENS_SYSTEM,
    SINQ,
    TRITANIUM,
    Server,
    make_csv_gz,
    order,
    prices_gz,
)


@pytest.fixture(scope="module")
def server():
    s = Server().start()
    try:
        yield s
    finally:
        s.stop()


def detail(server, region, type_id):
    r = server.get(f"/v1/market/{region}/{type_id}")
    assert r.status == 200, r.body
    return r.json()


def test_replace_mode_discards_previous_orders(server):
    D, S = DODIXIE_STATION, DODIXIE_SYSTEM
    first = [
        order(1001, TRITANIUM, 5.0, 100, False, D, S),
        order(1002, TRITANIUM, 6.0, 100, False, D, S),
    ]
    r = server.post_bytes("/v1/prices?market=dodixie", prices_gz(first))
    assert r.status == 200
    assert r.json() == {"status": "PRICES_UPDATED", "count": 2}
    second = [order(1003, TRITANIUM, 8.0, 300, False, D, S)]
    r = server.post_bytes("/v1/prices?market=dodixie&mode=replace", prices_gz(second))
    assert r.status == 200
    assert r.json() == {"status": "PRICES_UPDATED", "count": 1}
    b = detail(server, SINQ, TRITANIUM)
    assert b["sell"] == pytest.approx(8.0)
    assert b["sell_orders"] == 1
    assert b["sell_volume"] == 300


def test_append_mode_upserts_newer_issued_wins(server):
    R, S = RENS_STATION, RENS_SYSTEM
    first = [
        order(2001, TRITANIUM, 5.0, 100, False, R, S, issued="2025-01-02T00:00:00Z"),
        order(2002, TRITANIUM, 9.0, 100, False, R, S, issued="2025-01-02T00:00:00Z"),
    ]
    r = server.post_bytes("/v1/prices?market=rens", prices_gz(first))
    assert r.status == 200
    second = [
        # older than existing -> ignored
        order(2001, TRITANIUM, 4.0, 700, False, R, S, issued="2025-01-01T00:00:00Z"),
        # newer than existing -> replaces
        order(2002, TRITANIUM, 7.0, 200, False, R, S, issued="2025-01-03T00:00:00Z"),
        # new order
        order(2003, TRITANIUM, 8.0, 50, False, R, S, issued="2025-01-03T00:00:00Z"),
    ]
    r = server.post_bytes("/v1/prices?market=rens&mode=append", prices_gz(second))
    assert r.status == 200
    assert r.json()["status"] == "PRICES_UPDATED"
    b = detail(server, HEIMATAR, TRITANIUM)
    assert b["sell"] == pytest.approx(5.0)
    assert b["sell_orders"] == 3
    assert b["sell_volume"] == 350


def test_location_id_filter(server):
    H, S = HEK_STATION, HEK_SYSTEM
    other_loc = 60005695  # any other location id in the same system
    rows = [
        order(3001, TRITANIUM, 5.0, 100, False, H, S),
        order(3002, TRITANIUM, 6.0, 200, False, H, S),
        order(3003, TRITANIUM, 1.0, 999, False, other_loc, S),
    ]
    r = server.post_bytes(
        f"/v1/prices?market=hek&location_id={H}", prices_gz(rows)
    )
    assert r.status == 200
    assert r.json() == {"status": "PRICES_UPDATED", "count": 2}
    b = detail(server, METROPOLIS, TRITANIUM)
    assert b["sell"] == pytest.approx(5.0)
    assert b["sell_orders"] == 2
    assert b["sell_volume"] == 300


def test_prices_missing_column_is_invalid_format(server):
    cols = [c for c in PRICE_COLUMNS if c != "price"]
    data = make_csv_gz(cols, [[1] * len(cols)])
    r = server.post_bytes("/v1/prices?market=badcols", data)
    assert r.status == 400
    body = r.json()
    assert body["error"] == "INVALID_FORMAT"
    assert body["details"]


def test_prices_not_gzip_is_400(server):
    r = server.post_bytes("/v1/prices?market=badgz", b"this is not gzip data")
    assert r.status == 400
    assert r.json().get("details")


def test_stations_upload(server):
    data = make_csv_gz(
        ["location_id", "type", "name"],
        [
            [1035466617946, "Structure", "Perimeter - Tranquility Trading Tower"],
            [60003760, "Station", "Jita IV - Moon 4 - Caldari Navy Assembly Plant"],
        ],
    )
    r = server.post_bytes("/v1/stations", data)
    assert r.status == 200
    assert r.json() == {"status": "STATIONS_UPDATED", "count": 2}


def test_stations_wrong_columns_is_invalid_format(server):
    data = make_csv_gz(["location_id", "name"], [[1, "x"]])
    r = server.post_bytes("/v1/stations", data)
    assert r.status == 400
    body = r.json()
    assert body["error"] == "INVALID_FORMAT"
    assert body["details"]


def test_stations_not_gzip_is_400(server):
    r = server.post_bytes("/v1/stations", gzip.compress(b"")[:5])
    assert r.status == 400
