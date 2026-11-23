import pytest

from conftest import (
    AMARR_STATION, AMARR_SYSTEM, DOMAIN, FORGE, JITA_STATION, JITA_SYSTEM,
    PERIMETER_SYSTEM, PLEX, PRICE_COLUMNS, PYERITE, TRITANIUM, order,
    prices_gz, stations_gz,
)

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
STRUCTURE_ID = 1035466617946
STRUCTURE_NAME = "Perimeter - Tranquility Trading Tower"
UNKNOWN_LOCATION = 1099999999999


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def plex_book():
    """PLEX orders at Jita incl. one outlier on each side."""
    return [
        # sells: lowest 5e6 -> threshold 5e7
        order(1, PLEX, 5_000_000.0, 10, False),
        order(2, PLEX, 6_000_000.0, 90, False),
        order(3, PLEX, 7_000_000.0, 300, False),
        order(4, PLEX, 60_000_000.0, 10, False),  # outlier (> 10x lowest)
        # buys: highest 4e6 -> threshold 4e5
        order(5, PLEX, 4_000_000.0, 20, True),
        order(6, PLEX, 3_000_000.0, 180, True),
        order(7, PLEX, 2_000_000.0, 300, True),
        order(8, PLEX, 300_000.0, 50, True),  # outlier (< 10% highest)
    ]


def trit_book():
    return [
        order(20, TRITANIUM, 5.0, 1000, False),
        order(21, TRITANIUM, 4.0, 1000, True),
    ]


def assert_error(status, body, code, error):
    assert status == code, body
    assert isinstance(body, dict), body
    assert body.get("error") == error, body
    assert "details" in body


# ---------------------------------------------------------------- /v1/prices

def test_prices_upload_returns_count(server):
    status, body = server.upload_prices(plex_book())
    assert status == 200, body
    assert body == {"status": "PRICES_UPDATED", "count": 8}


def test_prices_upload_with_market_and_mode_params(server):
    status, body = server.upload_prices(trit_book(), market="amarr", mode="replace")
    assert status == 200, body
    assert body == {"status": "PRICES_UPDATED", "count": 2}


def test_prices_missing_column_is_invalid_format(server):
    cols = [c for c in PRICE_COLUMNS if c != "price"]
    rows = [order(1, PLEX, 5.0, 10, False)]
    status, body = server.post_bytes("/v1/prices", prices_gz(rows, columns=cols))
    assert_error(status, body, 400, "INVALID_FORMAT")


def test_prices_extra_column_is_invalid_format(server):
    cols = PRICE_COLUMNS + ["extra"]
    rows = [dict(order(1, PLEX, 5.0, 10, False), extra="x")]
    status, body = server.post_bytes("/v1/prices", prices_gz(rows, columns=cols))
    assert_error(status, body, 400, "INVALID_FORMAT")


def test_prices_not_gzip_is_400(server):
    status, body = server.post_bytes("/v1/prices", b"this is not gzip data")
    assert status == 400, body
    assert isinstance(body, dict) and "error" in body and "details" in body


def test_prices_replace_mode_discards_previous_orders(server):
    assert server.upload_prices(plex_book())[0] == 200
    assert server.upload_prices([order(100, PLEX, 9_000_000.0, 5, False)])[0] == 200
    status, body = server.get(f"/v1/market/{FORGE}/{PLEX}")
    assert status == 200, body
    assert body["sell_orders"] == 1
    assert body["buy_orders"] == 0
    assert body["sell"] == approx(9_000_000.0)
    assert body["sell_volume"] == 5


def test_prices_append_mode_upserts_newer_issued(server):
    assert server.upload_prices(
        [order(1, PLEX, 5_000_000.0, 10, False, issued="2025-01-01T00:00:00Z"),
         order(2, PLEX, 7_000_000.0, 20, False, issued="2025-01-01T00:00:00Z")]
    )[0] == 200
    status, _ = server.upload_prices(
        [order(1, PLEX, 6_000_000.0, 30, False, issued="2025-01-02T00:00:00Z"),
         order(3, PLEX, 8_000_000.0, 40, False, issued="2025-01-02T00:00:00Z")],
        mode="append",
    )
    assert status == 200
    status, body = server.get(f"/v1/market/{FORGE}/{PLEX}")
    assert status == 200, body
    assert body["sell_orders"] == 3
    assert body["sell"] == approx(6_000_000.0)
    assert body["sell_volume"] == 30 + 20 + 40


def test_prices_append_mode_keeps_newer_existing_order(server):
    assert server.upload_prices(
        [order(1, PLEX, 5_000_000.0, 10, False, issued="2025-01-05T00:00:00Z")]
    )[0] == 200
    status, _ = server.upload_prices(
        [order(1, PLEX, 6_000_000.0, 30, False, issued="2025-01-01T00:00:00Z")],
        mode="append",
    )
    assert status == 200
    status, body = server.get(f"/v1/market/{FORGE}/{PLEX}")
    assert status == 200, body
    assert body["sell_orders"] == 1
    assert body["sell"] == approx(5_000_000.0)
    assert body["sell_volume"] == 10


def test_prices_location_id_filter(server):
    rows = [
        order(1, PLEX, 5_000_000.0, 10, False),
        order(2, PLEX, 6_000_000.0, 10, False),
        order(3, PLEX, 4_000_000.0, 10, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]
    status, body = server.upload_prices(rows, location_id=JITA_STATION)
    assert status == 200, body
    assert body == {"status": "PRICES_UPDATED", "count": 2}
    status, body = server.get(f"/v1/market/{FORGE}/{PLEX}")
    assert status == 200, body
    assert body["sell_orders"] == 2
    assert body["sell"] == approx(5_000_000.0)


# -------------------------------------------------------------- /v1/stations

def test_stations_upload_returns_count(server):
    rows = [
        {"location_id": STRUCTURE_ID, "type": "Structure", "name": STRUCTURE_NAME},
        {"location_id": JITA_STATION, "type": "Station", "name": JITA_NAME},
    ]
    status, body = server.post_bytes("/v1/stations", stations_gz(rows))
    assert status == 200, body
    assert body == {"status": "STATIONS_UPDATED", "count": 2}


def test_stations_missing_column_is_invalid_format(server):
    rows = [{"location_id": STRUCTURE_ID, "name": STRUCTURE_NAME}]
    status, body = server.post_bytes(
        "/v1/stations", stations_gz(rows, columns=["location_id", "name"]))
    assert_error(status, body, 400, "INVALID_FORMAT")


def test_stations_not_gzip_is_400(server):
    status, body = server.post_bytes("/v1/stations", b"\x00\x01garbage")
    assert status == 400, body
    assert isinstance(body, dict) and "error" in body and "details" in body


# ------------------------------------------------------ /v1/market/{region}

def _load_region(server):
    rows = plex_book() + trit_book() + [
        # Different region: must not count for The Forge
        order(50, PYERITE, 10.0, 100, False, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
    ]
    assert server.upload_prices(rows)[0] == 200


def test_region_overview(server):
    _load_region(server)
    status, body = server.get(f"/v1/market/{FORGE}")
    assert status == 200, body
    assert body["name"] == "The Forge"
    assert body["sell_orders"] == 4
    assert body["buy_orders"] == 4
    # 10*5e6 + 90*6e6 + 300*7e6 + 1000*5 = 2.690005e9
    assert body["sell_value"] == approx(2.69)
    # 20*4e6 + 180*3e6 + 300*2e6 + 1000*4 = 1.220004e9
    assert body["buy_value"] == approx(1.22)
    assert body["unique_items"] == 2
    assert "types" not in body
    assert "hubs" not in body


def test_region_other_region(server):
    _load_region(server)
    status, body = server.get(f"/v1/market/{DOMAIN}")
    assert status == 200, body
    assert body["name"] == "Domain"
    assert body["sell_orders"] == 1
    assert body["buy_orders"] == 0
    assert body["unique_items"] == 1


def test_region_with_type_ids(server):
    _load_region(server)
    status, body = server.get(
        f"/v1/market/{FORGE}", params={"type_ids": f"{PLEX},{TRITANIUM},{PYERITE}"})
    assert status == 200, body
    types = body["types"]
    assert set(types) == {"PLEX", "Tritanium", "Pyerite"}
    plex = types["PLEX"]
    assert plex["buy"] == approx(4_000_000.0)
    assert plex["sell"] == approx(5_000_000.0)
    assert plex["split"] == approx(4_500_000.0)
    assert plex["buy_orders"] == 3
    assert plex["sell_orders"] == 3
    trit = types["Tritanium"]
    assert trit["buy"] == approx(4.0)
    assert trit["sell"] == approx(5.0)
    assert trit["split"] == approx(4.5)
    assert trit["buy_orders"] == 1
    assert trit["sell_orders"] == 1
    pye = types["Pyerite"]
    assert pye["buy"] is None
    assert pye["sell"] is None
    assert pye["split"] is None
    # overall stats still present
    assert body["name"] == "The Forge"
    assert body["sell_orders"] == 4


def _load_hubs(server):
    status, _ = server.upload_stations([
        {"location_id": STRUCTURE_ID, "type": "Structure", "name": STRUCTURE_NAME},
    ])
    assert status == 200
    rows = [
        order(1, PLEX, 5_000_000.0, 1000, False),
        order(2, PLEX, 5_000_000.0, 1000, False),
        order(3, PLEX, 5_000_000.0, 1000, False),
        order(4, PLEX, 5_000_000.0, 1000, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(5, PLEX, 5_500_000.0, 1000, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(6, PLEX, 5_000_000.0, 100, False, location_id=UNKNOWN_LOCATION,
              system_id=PERIMETER_SYSTEM),
    ]
    assert server.upload_prices(rows)[0] == 200


def test_region_hubs(server):
    _load_hubs(server)
    status, body = server.get(f"/v1/market/{FORGE}", params={"hubs": 3})
    assert status == 200, body
    hubs = body["hubs"]
    assert [h["station"] for h in hubs] == [
        JITA_NAME, STRUCTURE_NAME, str(UNKNOWN_LOCATION)]
    assert [h["orders"] for h in hubs] == [3, 2, 1]
    assert hubs[0]["sell_value"] == approx(15.0)
    assert hubs[1]["sell_value"] == approx(10.5)
    assert hubs[2]["sell_value"] == approx(0.5)
    assert body["sell_orders"] == 6
    assert body["sell_value"] == approx(26.0)


def test_region_hubs_limited(server):
    _load_hubs(server)
    status, body = server.get(f"/v1/market/{FORGE}", params={"hubs": 1})
    assert status == 200, body
    assert len(body["hubs"]) == 1
    assert body["hubs"][0]["station"] == JITA_NAME
    assert body["hubs"][0]["orders"] == 3


def test_region_unknown_is_404(server):
    _load_region(server)
    status, body = server.get("/v1/market/99999999")
    assert_error(status, body, 404, "UNKNOWN_ITEMS")


def test_region_unknown_type_ids_is_404(server):
    _load_region(server)
    status, body = server.get(
        f"/v1/market/{FORGE}", params={"type_ids": f"{PLEX},999999999"})
    assert_error(status, body, 404, "UNKNOWN_ITEMS")


# --------------------------------------------- /v1/market/{region}/{type}

def test_type_detail(server):
    _load_region(server)
    status, body = server.get(f"/v1/market/{FORGE}/{PLEX}")
    assert status == 200, body
    assert body["name"] == "PLEX"
    assert body["buy"] == approx(4_000_000.0)
    assert body["sell"] == approx(5_000_000.0)
    # sells 400 units -> 20 units: 10@5e6 + 10@6e6
    assert body["sell_5pct"] == approx(5_500_000.0)
    # buys 500 units -> 25 units: 20@4e6 + 5@3e6
    assert body["buy_5pct"] == approx(3_800_000.0)
    assert body["buy_orders"] == 3
    assert body["sell_orders"] == 3
    assert body["buy_threshold"] == approx(400_000.0)
    assert body["sell_threshold"] == approx(50_000_000.0)
    assert body["buy_volume"] == 500
    assert body["sell_volume"] == 400
    # total_value is reported in billions (QA round 1: "domain vargur")
    assert body["total_value"] == approx(5_500_000.0 * 400 / 1e9)


def test_type_detail_spec_example_buy_5pct(server):
    rows = [
        order(1, TRITANIUM, 10.0, 100, True),
        order(2, TRITANIUM, 9.0, 50, True),
        order(3, TRITANIUM, 8.0, 350, True),
        order(4, TRITANIUM, 12.0, 100, False),
    ]
    assert server.upload_prices(rows)[0] == 200
    status, body = server.get(f"/v1/market/{FORGE}/{TRITANIUM}")
    assert status == 200, body
    assert body["name"] == "Tritanium"
    assert body["buy_5pct"] == approx(10.0)
    assert body["buy_volume"] == 500
    assert body["buy_threshold"] == approx(1.0)


def test_type_detail_unknown_type_is_404(server):
    _load_region(server)
    status, body = server.get(f"/v1/market/{FORGE}/999999999")
    assert_error(status, body, 404, "UNKNOWN_ITEMS")


def test_type_detail_unknown_region_is_404(server):
    _load_region(server)
    status, body = server.get(f"/v1/market/99999999/{PLEX}")
    assert_error(status, body, 404, "UNKNOWN_ITEMS")


# ---------------------------------------------------- /v1/hub-compare/{type}

def test_hub_compare(server):
    assert server.upload_prices(plex_book(), market="jita")[0] == 200
    amarr_rows = [order(60, PYERITE, 10.0, 100, False, location_id=AMARR_STATION,
                        system_id=AMARR_SYSTEM)]
    assert server.upload_prices(amarr_rows, market="amarr")[0] == 200

    status, body = server.get(f"/v1/hub-compare/{PLEX}")
    assert status == 200, body
    assert body["jita_sell"] == approx(5_000_000.0)
    assert body["jita_buy"] == approx(4_000_000.0)
    assert body["jita_sell_volume"] == approx(400)
    assert body["jita_buy_volume"] == approx(500)
    assert body["jita_sell_5pct"] == approx(5_500_000.0)
    assert body["jita_buy_5pct"] == approx(3_800_000.0)
    assert body["jita_value"] == approx(2.2)
    for suffix in ("sell", "buy", "sell_volume", "buy_volume", "value",
                   "sell_5pct", "buy_5pct"):
        assert f"amarr_{suffix}" in body, body
        assert body[f"amarr_{suffix}"] is None, body
    for hub in ("dodixie", "rens", "hek"):
        assert not any(k.startswith(hub + "_") for k in body), body


def test_hub_compare_only_jita_keys(server):
    assert server.upload_prices(plex_book(), market="jita")[0] == 200
    status, body = server.get(f"/v1/hub-compare/{PLEX}")
    assert status == 200, body
    assert set(body) == {
        "jita_sell", "jita_buy", "jita_sell_volume", "jita_buy_volume",
        "jita_value", "jita_sell_5pct", "jita_buy_5pct",
    }


def test_hub_compare_no_data_is_404(server):
    status, body = server.get(f"/v1/hub-compare/{PLEX}")
    assert_error(status, body, 404, "NO_PRICE_DATA")
