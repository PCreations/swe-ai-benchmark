import pytest

from conftest import (
    AMARR_STATION,
    AMARR_SYSTEM,
    FORGE,
    JITA_STATION,
    JITA_SYSTEM,
    PERIMETER_STATION,
    PERIMETER_SYSTEM,
    PLEX,
    PYERITE,
    TRITANIUM,
    Server,
    make_csv_gz,
    order,
    prices_gz,
)

STRUCTURE_ID = 1035466617946
STRUCTURE_NAME = "Perimeter - Tranquility Trading Tower"
UNKNOWN_LOC = 1099999999999


@pytest.fixture(scope="module")
def hub_server():
    s = Server().start()
    try:
        st = make_csv_gz(
            ["location_id", "type", "name"],
            [[STRUCTURE_ID, "Structure", STRUCTURE_NAME]],
        )
        r = s.post_bytes("/v1/stations", st)
        assert r.status == 200, r.body
        orders = []
        oid = 100
        # Jita: 4 sell orders, Perimeter station: 3, structure: 2, unknown: 1
        for loc, sysid, n in [
            (JITA_STATION, JITA_SYSTEM, 4),
            (PERIMETER_STATION, PERIMETER_SYSTEM, 3),
            (STRUCTURE_ID, PERIMETER_SYSTEM, 2),
            (UNKNOWN_LOC, JITA_SYSTEM, 1),
        ]:
            for _ in range(n):
                oid += 1
                orders.append(order(oid, TRITANIUM, 1000000.0, 1000, False, loc, sysid))
        r = s.post_bytes("/v1/prices?market=jita", prices_gz(orders))
        assert r.status == 200, r.body
        yield s
    finally:
        s.stop()


def test_region_hubs(hub_server):
    r = hub_server.get(f"/v1/market/{FORGE}?hubs=4")
    assert r.status == 200
    body = r.json()
    assert body["name"] == "The Forge"
    assert body["hubs"] == [
        {
            "station": "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
            "orders": 4,
            "sell_value": pytest.approx(4.0),
        },
        {
            "station": "Perimeter VI - Ytiri Storage",
            "orders": 3,
            "sell_value": pytest.approx(3.0),
        },
        {"station": STRUCTURE_NAME, "orders": 2, "sell_value": pytest.approx(2.0)},
        {"station": str(UNKNOWN_LOC), "orders": 1, "sell_value": pytest.approx(1.0)},
    ]


def test_region_hubs_limited(hub_server):
    r = hub_server.get(f"/v1/market/{FORGE}?hubs=2")
    assert r.status == 200
    hubs = r.json()["hubs"]
    assert [h["station"] for h in hubs] == [
        "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        "Perimeter VI - Ytiri Storage",
    ]


def test_hub_detail_uses_regional_hub(hub_server):
    r = hub_server.get(f"/v1/market/{FORGE}?type_ids={TRITANIUM}")
    assert r.status == 200
    t = r.json()["types"]["Tritanium"]
    assert t["sell"] == pytest.approx(1000000.0)
    assert t["sell_orders"] == 4
    assert t["buy"] is None


# ---------------------------------------------------------------- hub-compare


@pytest.fixture(scope="module")
def compare_server():
    s = Server().start()
    try:
        J, JS = JITA_STATION, JITA_SYSTEM
        A, AS = AMARR_STATION, AMARR_SYSTEM
        jita = [
            order(1, PLEX, 5000000.0, 100, False, J, JS),
            order(2, PLEX, 6000000.0, 1900, False, J, JS),
            order(3, PLEX, 1000000000.0, 5, False, J, JS),  # outlier
            order(4, PLEX, 4000000.0, 50, True, J, JS),
            order(5, PLEX, 3000000.0, 950, True, J, JS),
            order(6, TRITANIUM, 5.0, 1000, False, J, JS),
        ]
        amarr = [
            order(21, PLEX, 5500000.0, 1000, False, A, AS),
            order(22, TRITANIUM, 6.0, 1000, False, A, AS),
        ]
        r = s.post_bytes("/v1/prices?market=jita", prices_gz(jita))
        assert r.status == 200, r.body
        r = s.post_bytes("/v1/prices?market=amarr", prices_gz(amarr))
        assert r.status == 200, r.body
        yield s
    finally:
        s.stop()


def test_hub_compare_plex(compare_server):
    r = compare_server.get(f"/v1/hub-compare/{PLEX}")
    assert r.status == 200
    b = r.json()
    assert b["jita_sell"] == pytest.approx(5000000.0)
    assert b["jita_buy"] == pytest.approx(4000000.0)
    assert b["jita_sell_volume"] == pytest.approx(2000)
    assert b["jita_buy_volume"] == pytest.approx(1000)
    assert b["jita_sell_5pct"] == pytest.approx(5000000.0)
    assert b["jita_buy_5pct"] == pytest.approx(4000000.0)
    assert b["jita_value"] == pytest.approx(10.0)
    assert b["amarr_sell"] == pytest.approx(5500000.0)
    assert b["amarr_sell_volume"] == pytest.approx(1000)
    assert b["amarr_sell_5pct"] == pytest.approx(5500000.0)
    assert b["amarr_value"] == pytest.approx(5.5)
    assert b["amarr_buy"] is None
    assert b["amarr_buy_5pct"] is None
    for hub in ("dodixie", "rens", "hek"):
        assert not any(k.startswith(hub + "_") for k in b), b


def test_hub_compare_missing_item_is_null(compare_server):
    r = compare_server.get(f"/v1/hub-compare/{PYERITE}")
    assert r.status == 200
    b = r.json()
    for hub in ("jita", "amarr"):
        assert b[f"{hub}_sell"] is None
        assert b[f"{hub}_buy"] is None
        assert b[f"{hub}_sell_5pct"] is None
        assert b[f"{hub}_buy_5pct"] is None
    assert not any(k.startswith("dodixie_") for k in b)


def test_hub_compare_no_data_404():
    s = Server().start()
    try:
        r = s.get(f"/v1/hub-compare/{PLEX}")
        assert r.status == 404
        body = r.json()
        assert body["error"] == "NO_PRICE_DATA"
        assert "details" in body
    finally:
        s.stop()
