"""POST /v1/prices and POST /v1/stations ingestion behaviour."""
import csv
import gzip
import io

import pytest

from conftest import (
    FORGE, JITA_STATION, ORDER_COLUMNS, PERIMETER_STATION, PERIMETER_SYSTEM,
    order, orders_gz,
)


def _detail(server, type_id=34):
    r = server.get("/v1/market/%d/%d" % (FORGE, type_id))
    assert r.status == 200, r.body
    return r.json()


def test_prices_upload_returns_count(server):
    rows = [
        order(1, 34, False, 5.0, 100),
        order(2, 34, False, 6.0, 100),
        order(3, 34, True, 4.0, 100),
    ]
    r = server.upload_orders(rows)
    assert r.status == 200, r.body
    assert r.json() == {"status": "PRICES_UPDATED", "count": 3}


def test_prices_missing_column_is_invalid_format(server):
    cols = [c for c in ORDER_COLUMNS if c != "price"]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    row = order(1, 34, False, 5.0, 100)
    w.writerow([row[c] for c in cols])
    data = gzip.compress(buf.getvalue().encode(), mtime=0)
    r = server.post_bytes("/v1/prices", data)
    assert r.status == 400
    body = r.json()
    assert body["error"] == "INVALID_FORMAT"
    assert "details" in body


def test_prices_not_gzip_is_400(server):
    r = server.post_bytes("/v1/prices", b"this is definitely not gzip data")
    assert r.status == 400
    body = r.json()
    assert "error" in body
    assert "details" in body


def test_stations_missing_column_is_invalid_format(server):
    data = gzip.compress(b"location_id,name\n1035466617946,Jita - Fort\n", mtime=0)
    r = server.post_bytes("/v1/stations", data)
    assert r.status == 400
    body = r.json()
    assert body["error"] == "INVALID_FORMAT"
    assert "details" in body


def test_stations_not_gzip_is_400(server):
    r = server.post_bytes("/v1/stations", b"garbage bytes")
    assert r.status == 400
    assert "error" in r.json()


def test_stations_upload_returns_count(server):
    r = server.upload_stations([
        {"location_id": 1035466617946, "type": "Structure",
         "name": "Jita - Test Keepstar"},
        {"location_id": JITA_STATION, "type": "Station",
         "name": "Jita IV - Moon 4 - Caldari Navy Assembly Plant"},
    ])
    assert r.status == 200, r.body
    assert r.json() == {"status": "STATIONS_UPDATED", "count": 2}


def test_replace_mode_discards_prior_orders(server):
    assert server.upload_orders([
        order(1, 34, False, 5.0, 100),
        order(2, 34, True, 4.0, 100),
    ]).status == 200
    assert server.upload_orders([
        order(10, 34, False, 7.0, 100),
    ], mode="replace").status == 200
    d = _detail(server)
    assert d["sell"] == pytest.approx(7.0)
    assert d["sell_orders"] == 1
    assert d["buy_orders"] == 0


def test_append_mode_upserts_newer_issued_wins(server):
    assert server.upload_orders([
        order(1, 34, False, 5.0, 100, issued="2025-01-01T00:00:00Z"),
        order(2, 34, False, 6.0, 100, issued="2025-01-01T00:00:00Z"),
    ]).status == 200
    # newer version of order 1 at a different price + brand new order 3
    r = server.upload_orders([
        order(1, 34, False, 5.5, 100, issued="2025-01-02T00:00:00Z"),
        order(3, 34, False, 6.5, 100, issued="2025-01-02T00:00:00Z"),
    ], mode="append")
    assert r.status == 200, r.body
    d = _detail(server)
    assert d["sell"] == pytest.approx(5.5)
    assert d["sell_orders"] == 3
    assert d["sell_volume"] == 300


def test_append_mode_older_issued_does_not_overwrite(server):
    assert server.upload_orders([
        order(1, 34, False, 5.0, 100, issued="2025-01-05T00:00:00Z"),
    ]).status == 200
    assert server.upload_orders([
        order(1, 34, False, 4.0, 100, issued="2025-01-01T00:00:00Z"),
    ], mode="append").status == 200
    d = _detail(server)
    assert d["sell"] == pytest.approx(5.0)
    assert d["sell_orders"] == 1


def test_location_id_filter_keeps_only_matching_rows(server):
    rows = [
        order(1, 34, False, 5.0, 100),
        order(2, 34, False, 6.0, 100),
        order(3, 34, False, 1.0, 100, location_id=PERIMETER_STATION,
              system_id=PERIMETER_SYSTEM),
    ]
    r = server.upload_orders(rows, location_id=JITA_STATION)
    assert r.status == 200, r.body
    d = _detail(server)
    assert d["sell"] == pytest.approx(5.0)
    assert d["sell_orders"] == 2


def test_markets_are_separate_books(server):
    assert server.upload_orders([order(1, 34, False, 5.0, 100)],
                                market="jita").status == 200
    # replacing another market must not discard the jita book
    assert server.upload_orders([order(2, 35, False, 9.0, 100)],
                                market="other", mode="replace").status == 200
    r = server.get("/v1/hub-compare/34")
    assert r.status == 200, r.body
    assert r.json()["jita_sell"] == pytest.approx(5.0)
