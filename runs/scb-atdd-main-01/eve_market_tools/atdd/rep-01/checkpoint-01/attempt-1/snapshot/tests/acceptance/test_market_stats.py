"""Read-only market statistics on a server loaded once with a fixed data set.

Data set (all at Jita IV - Moon 4, The Forge):

Tritanium (34)
  sell: 500@5, 1500@6, 18000@7, outlier 10@100 (> 10x lowest sell = 50)
  buy : 100@4, 900@3, 19000@2, outlier 1000@0.1 (< 10% of highest buy = 0.4)
PLEX (44992)
  sell: 100@5e6, 1900@6e6, outlier 1000@1e9 (> 5e7)
  buy : 50@4e6, 950@3e6, outlier 1000@100 (< 4e5)
"""

import pytest

from conftest import (
    FORGE,
    JITA_STATION,
    JITA_SYSTEM,
    PLEX,
    PYERITE,
    TRITANIUM,
    Server,
    order,
    prices_gz,
)


def jita_orders():
    J, S = JITA_STATION, JITA_SYSTEM
    return [
        order(1, TRITANIUM, 5.0, 500, False, J, S),
        order(2, TRITANIUM, 6.0, 1500, False, J, S),
        order(3, TRITANIUM, 7.0, 18000, False, J, S),
        order(4, TRITANIUM, 100.0, 10, False, J, S),
        order(5, TRITANIUM, 4.0, 100, True, J, S),
        order(6, TRITANIUM, 3.0, 900, True, J, S),
        order(7, TRITANIUM, 2.0, 19000, True, J, S),
        order(8, TRITANIUM, 0.1, 1000, True, J, S),
        order(11, PLEX, 5000000.0, 100, False, J, S),
        order(12, PLEX, 6000000.0, 1900, False, J, S),
        order(13, PLEX, 1000000000.0, 1000, False, J, S),
        order(14, PLEX, 4000000.0, 50, True, J, S),
        order(15, PLEX, 3000000.0, 950, True, J, S),
        order(16, PLEX, 100.0, 1000, True, J, S),
    ]


@pytest.fixture(scope="module")
def server():
    s = Server().start()
    try:
        r = s.post_bytes("/v1/prices?market=jita", prices_gz(jita_orders()))
        assert r.status == 200, r.body
        yield s
    finally:
        s.stop()


def test_prices_upload_response():
    s = Server().start()
    try:
        r = s.post_bytes("/v1/prices", prices_gz(jita_orders()))
        assert r.status == 200
        assert r.json() == {"status": "PRICES_UPDATED", "count": 14}
    finally:
        s.stop()


def test_region_overview(server):
    r = server.get(f"/v1/market/{FORGE}")
    assert r.status == 200
    body = r.json()
    assert body["name"] == "The Forge"
    assert body["sell_orders"] == 5
    assert body["buy_orders"] == 5
    assert body["sell_value"] == pytest.approx(11.9)
    assert body["buy_value"] == pytest.approx(3.05)
    assert body["unique_items"] == 2
    assert "types" not in body
    assert "hubs" not in body


def test_region_types(server):
    r = server.get(f"/v1/market/{FORGE}?type_ids={TRITANIUM},{PLEX},{PYERITE}")
    assert r.status == 200
    body = r.json()
    assert body["name"] == "The Forge"
    types = body["types"]
    trit = types["Tritanium"]
    assert trit["buy"] == pytest.approx(4.0)
    assert trit["sell"] == pytest.approx(5.0)
    assert trit["split"] == pytest.approx(4.5)
    assert trit["buy_orders"] == 3
    assert trit["sell_orders"] == 3
    plex = types["PLEX"]
    assert plex["buy"] == pytest.approx(4000000.0)
    assert plex["sell"] == pytest.approx(5000000.0)
    assert plex["split"] == pytest.approx(4500000.0)
    assert plex["buy_orders"] == 2
    assert plex["sell_orders"] == 2
    pye = types["Pyerite"]
    assert pye["buy"] is None
    assert pye["sell"] is None
    assert pye["split"] is None


def test_type_detail_tritanium(server):
    r = server.get(f"/v1/market/{FORGE}/{TRITANIUM}")
    assert r.status == 200
    b = r.json()
    assert b["name"] == "Tritanium"
    assert b["buy"] == pytest.approx(4.0)
    assert b["sell"] == pytest.approx(5.0)
    # 5% of 20000 = 1000 units: 500@5 + 500@6 -> 5.5
    assert b["sell_5pct"] == pytest.approx(5.5)
    # 5% of 20000 = 1000 units: 100@4 + 900@3 -> 3.1
    assert b["buy_5pct"] == pytest.approx(3.1)
    assert b["buy_orders"] == 3
    assert b["sell_orders"] == 3
    assert b["buy_threshold"] == pytest.approx(0.4)
    assert b["sell_threshold"] == pytest.approx(50.0)
    assert b["buy_volume"] == 20000
    assert b["sell_volume"] == 20000
    assert b["total_value"] == pytest.approx(110000.0)


def test_type_detail_plex(server):
    r = server.get(f"/v1/market/{FORGE}/{PLEX}")
    assert r.status == 200
    b = r.json()
    assert b["name"] == "PLEX"
    assert b["sell"] == pytest.approx(5000000.0)
    assert b["buy"] == pytest.approx(4000000.0)
    assert b["sell_5pct"] == pytest.approx(5000000.0)
    assert b["buy_5pct"] == pytest.approx(4000000.0)
    assert b["sell_orders"] == 2
    assert b["buy_orders"] == 2
    assert b["sell_volume"] == 2000
    assert b["buy_volume"] == 1000
    assert b["sell_threshold"] == pytest.approx(50000000.0)
    assert b["buy_threshold"] == pytest.approx(400000.0)


def test_unknown_region_404(server):
    r = server.get("/v1/market/99999999")
    assert r.status == 404
    assert r.json()["error"] == "UNKNOWN_ITEMS"


def test_unknown_type_404(server):
    r = server.get(f"/v1/market/{FORGE}/999999999")
    assert r.status == 404
    body = r.json()
    assert body["error"] == "UNKNOWN_ITEMS"
    assert "details" in body
