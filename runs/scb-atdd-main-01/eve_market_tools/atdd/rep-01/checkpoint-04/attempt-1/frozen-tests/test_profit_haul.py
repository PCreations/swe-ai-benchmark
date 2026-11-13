"""Acceptance tests for GET /v1/profit/haul.

Map facts (from the SDE): Perimeter is 1 jump from Jita, Gekutami is 7 jumps.
Tritanium is 0.01 m3 per unit.
"""

import pytest

from conftest import (
    FORGE,
    JITA_STATION,
    JITA_SYSTEM,
    PERIMETER_STATION,
    PERIMETER_SYSTEM,
    TRITANIUM,
    Server,
    order,
    prices_gz,
)
from profit_helpers import ago, history_rows, volumes_gz

PERIMETER_NAME = "Perimeter VI - Ytiri Storage"
GEKUTAMI_STATION, GEKUTAMI_SYSTEM = 60000274, 30000149
GEKUTAMI_NAME = "Gekutami V - Moon 1 - Prompt Delivery Storage"
APPROX = dict(rel=1e-6, abs=1e-6)


def haul_orders():
    J = (JITA_STATION, JITA_SYSTEM)
    P = (PERIMETER_STATION, PERIMETER_SYSTEM)
    G = (GEKUTAMI_STATION, GEKUTAMI_SYSTEM)
    return [
        # Destination hub sell orders (competition: 1 / 2 / 3)
        order(1, TRITANIUM, 2000.0, 1000, False, *J, issued=ago(minutes=0)),
        order(2, TRITANIUM, 2100.0, 1000, False, *J, issued=ago(minutes=30)),
        order(3, TRITANIUM, 2200.0, 1000, False, *J, issued=ago(hours=3)),
        order(4, TRITANIUM, 2300.0, 1000, False, *J, issued=ago(days=3)),
        # Cheap source within range
        order(10, TRITANIUM, 1000.0, 100, False, *P, issued=ago(days=2)),
        # Source too expensive for a 20% margin
        order(11, TRITANIUM, 1850.0, 30, False, *P, issued=ago(days=2)),
        # Very cheap but 7 jumps away
        order(12, TRITANIUM, 500.0, 50, False, *G, issued=ago(days=2)),
    ]


@pytest.fixture(scope="module")
def haul_srv():
    s = Server().start()
    try:
        r = s.post_bytes("/v1/prices?market=jita", prices_gz(haul_orders()))
        assert r.status == 200, r.body
        r = s.post_bytes(
            "/v1/volumes", volumes_gz(history_rows(FORGE, TRITANIUM, 2000.0, 1_000_000))
        )
        assert r.status == 200, r.body
        yield s
    finally:
        s.stop()


def haul(server, query="hub=jita&capacity=1000"):
    r = server.get("/v1/profit/haul?" + query)
    assert r.status == 200, r.body
    return r.json()


def test_haul_purchases_within_range(haul_srv):
    body = haul(haul_srv)
    assert set(body["purchases"]) == {PERIMETER_NAME}
    rows = body["purchases"][PERIMETER_NAME]
    assert len(rows) == 1
    assert rows[0]["item"] == "Tritanium"
    assert rows[0]["quantity"] == 100
    assert rows[0]["total"] == pytest.approx(100000.0, **APPROX)
    assert body["cost"] == pytest.approx(100000.0, **APPROX)
    assert body["profit"] > 0


def test_haul_sales_entry(haul_srv):
    body = haul(haul_srv)
    assert set(body["sales"]) == {"Tritanium"}
    s = body["sales"]["Tritanium"]
    assert s["sell_price"] == pytest.approx(1990.0, **APPROX)
    assert s["total"] == 100
    assert s["volume"] == pytest.approx(1.0, **APPROX)
    assert s["revenue"] == pytest.approx(199000.0, **APPROX)


def test_haul_sell_competition(haul_srv):
    comp = haul(haul_srv)["sales"]["Tritanium"]["competition"]
    assert comp == {"5_minutes": 1, "1_hour": 2, "1_day": 3}


def test_haul_capacity_limits_quantity(haul_srv):
    body = haul(haul_srv, "hub=jita&capacity=0.505")
    rows = body["purchases"][PERIMETER_NAME]
    assert sum(r["quantity"] for r in rows) == 50
    assert body["sales"]["Tritanium"]["total"] == 50
    assert body["sales"]["Tritanium"]["volume"] == pytest.approx(0.5, **APPROX)


def test_haul_max_jumps_extends_range(haul_srv):
    body = haul(haul_srv, "hub=jita&capacity=1000&max_jumps=10")
    assert set(body["purchases"]) == {PERIMETER_NAME, GEKUTAMI_NAME}
    g = body["purchases"][GEKUTAMI_NAME]
    assert [(r["item"], r["quantity"]) for r in g] == [("Tritanium", 50)]
    assert g[0]["total"] == pytest.approx(25000.0, **APPROX)
    assert body["sales"]["Tritanium"]["total"] == 150


def test_haul_daily_value_filter(haul_srv):
    body = haul(haul_srv, "hub=jita&capacity=1000&daily_value=3000000000")
    assert body["purchases"] == {}
    assert body["sales"] == {}


def test_haul_effective_timestamp_overwritten_by_new_upload(make_server):
    s = make_server()
    r = s.post_bytes(
        "/v1/volumes", volumes_gz(history_rows(FORGE, TRITANIUM, 2000.0, 1_000_000))
    )
    assert r.status == 200, r.body
    later = order(
        99, TRITANIUM, 50000.0, 1, False, GEKUTAMI_STATION, GEKUTAMI_SYSTEM,
        issued=ago(days=-2),
    )
    r = s.post_bytes("/v1/prices?market=jita", prices_gz(haul_orders() + [later]))
    assert r.status == 200, r.body
    comp = haul(s)["sales"]["Tritanium"]["competition"]
    # effective timestamp is now 2 days later -> every Jita order is older than a day
    assert comp == {"5_minutes": 0, "1_hour": 0, "1_day": 0}
    r = s.post_bytes("/v1/prices?market=jita", prices_gz(haul_orders()))
    assert r.status == 200, r.body
    comp = haul(s)["sales"]["Tritanium"]["competition"]
    assert comp == {"5_minutes": 1, "1_hour": 2, "1_day": 3}
