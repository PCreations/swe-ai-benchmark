"""POST /v1/prices and POST /v1/stations."""

import gzip

from conftest import (
    HEIMATAR,
    PRICE_COLUMNS,
    RENS_STATION,
    RENS_SYSTEM,
    gz_csv,
    order,
)

R, RS = RENS_STATION, RENS_SYSTEM
OTHER_LOCATION = 1050000000000


def rens_type(srv, type_id=34):
    status, body = srv.get(f"/v1/market/{HEIMATAR}/{type_id}")
    assert status == 200, body
    return body


def test_prices_upload_returns_count(fresh_server):
    rows = [
        order(1, 34, 50.0, 100, False, R, RS),
        order(2, 34, 40.0, 100, True, R, RS),
        order(3, 35, 10.0, 100, False, R, RS),
    ]
    status, body = fresh_server.upload_prices(rows, market="rens")
    assert status == 200
    assert body == {"status": "PRICES_UPDATED", "count": 3}


def test_prices_default_market_accepts_upload(fresh_server):
    rows = [order(9001, 34, 5.0, 10, False, 60003760, 30000142)]
    status, body = fresh_server.upload_prices(rows)
    assert status == 200
    assert body == {"status": "PRICES_UPDATED", "count": 1}


def test_replace_discards_previous_orders(fresh_server):
    srv = fresh_server
    status, _ = srv.upload_prices(
        [
            order(11, 34, 50.0, 100, False, R, RS),
            order(12, 34, 60.0, 100, False, R, RS),
        ],
        market="rens",
    )
    assert status == 200
    status, _ = srv.upload_prices(
        [order(13, 34, 70.0, 100, False, R, RS)], market="rens", mode="replace"
    )
    assert status == 200
    body = rens_type(srv)
    assert body["sell"] == 70.0
    assert body["sell_orders"] == 1
    assert body["sell_volume"] == 100


def test_append_upserts_newer_issued_wins(fresh_server):
    srv = fresh_server
    status, _ = srv.upload_prices(
        [
            order(21, 34, 50.0, 100, False, R, RS, issued="2024-01-02T00:00:00Z"),
            order(22, 34, 60.0, 100, False, R, RS, issued="2024-01-02T00:00:00Z"),
        ],
        market="rens",
        mode="replace",
    )
    assert status == 200
    # Older version of order 21 must be ignored; order 23 is new.
    status, body = srv.upload_prices(
        [
            order(21, 34, 40.0, 100, False, R, RS, issued="2024-01-01T00:00:00Z"),
            order(23, 34, 55.0, 100, False, R, RS, issued="2024-01-03T00:00:00Z"),
        ],
        market="rens",
        mode="append",
    )
    assert status == 200
    assert body["status"] == "PRICES_UPDATED"
    body = rens_type(srv)
    assert body["sell"] == 50.0
    assert body["sell_orders"] == 3
    assert body["sell_volume"] == 300

    # Newer version of order 22 replaces the older one.
    status, _ = srv.upload_prices(
        [order(22, 34, 45.0, 30, False, R, RS, issued="2024-01-05T00:00:00Z")],
        market="rens",
        mode="append",
    )
    assert status == 200
    body = rens_type(srv)
    assert body["sell"] == 45.0
    assert body["sell_orders"] == 3
    assert body["sell_volume"] == 230


def test_location_id_filter_keeps_only_matching_rows(fresh_server):
    srv = fresh_server
    status, body = srv.upload_prices(
        [
            order(31, 34, 50.0, 100, False, R, RS),
            order(32, 34, 30.0, 100, False, OTHER_LOCATION, RS),
            order(33, 34, 31.0, 100, False, OTHER_LOCATION, RS),
        ],
        market="rens",
        mode="replace",
        location_id=R,
    )
    assert status == 200
    assert body["status"] == "PRICES_UPDATED"
    body = rens_type(srv)
    assert body["sell"] == 50.0
    assert body["sell_orders"] == 1
    assert body["sell_volume"] == 100


def test_prices_missing_column_is_invalid_format(fresh_server):
    cols = [c for c in PRICE_COLUMNS if c != "price"]
    row = order(41, 34, 5.0, 1, False, R, RS)
    payload = gz_csv(cols, [[row[c] for c in cols]])
    status, body = fresh_server.post_bytes("/v1/prices", payload)
    assert status == 400
    assert body["error"] == "INVALID_FORMAT"
    assert isinstance(body["details"], str) and body["details"]


def test_prices_wrong_column_name_is_invalid_format(fresh_server):
    cols = ["order_identifier" if c == "order_id" else c for c in PRICE_COLUMNS]
    row = order(42, 34, 5.0, 1, False, R, RS)
    payload = gz_csv(cols, [[row[c] for c in PRICE_COLUMNS]])
    status, body = fresh_server.post_bytes("/v1/prices", payload)
    assert status == 400
    assert body["error"] == "INVALID_FORMAT"


def test_prices_not_gzip_is_400(fresh_server):
    status, body = fresh_server.post_bytes(
        "/v1/prices", b"order_id,duration\n1,2\n"
    )
    assert status == 400
    assert isinstance(body, dict)
    assert body.get("details")


def test_stations_upload_returns_count(fresh_server):
    status, body = fresh_server.upload_stations(
        [
            [1030000000009, "Structure", "Perimeter - Some Keepstar"],
            [60003760, "Station", "Jita IV - Moon 4 - Caldari Navy Assembly Plant"],
        ]
    )
    assert status == 200
    assert body == {"status": "STATIONS_UPDATED", "count": 2}


def test_stations_missing_column_is_invalid_format(fresh_server):
    payload = gz_csv(["location_id", "name"], [[1030000000010, "Jita - X"]])
    status, body = fresh_server.post_bytes("/v1/stations", payload)
    assert status == 400
    assert body["error"] == "INVALID_FORMAT"
    assert isinstance(body["details"], str) and body["details"]


def test_stations_bad_gzip_is_400(fresh_server):
    status, body = fresh_server.post_bytes(
        "/v1/stations", gzip.compress(b"location_id,type,name\n1,Station,x\n")[:10]
    )
    assert status == 400
    assert isinstance(body, dict)
    assert body.get("details")
