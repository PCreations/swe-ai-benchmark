"""GET /v1/profit/haul -- buy nearby, haul to the hub and list as sell orders.

Radio S is 1.0 m3. Perimeter is 1 jump from Jita, Gekutami 7 jumps.
Lowest Jita sell order for Radio S is 12,000 -> list at 11,990 (4 significant
digits undercut).
"""

import pytest

from conftest import Server, order
from profit_common import (
    GEKUTAMI_STATION,
    GEKUTAMI_SYSTEM,
    MULTI_S,
    PERIMETER_NPC_NAME,
    PERIMETER_NPC_STATION,
    PERIMETER_SYSTEM,
    RADIO_S,
    ago,
    anchor_order,
    history_rows,
    jita,
    upload_volumes,
)

APPROX = dict(rel=1e-6, abs=0.01)


def perimeter(oid, tid, price, vol):
    return order(oid, tid, price, vol, False, PERIMETER_NPC_STATION,
                 PERIMETER_SYSTEM, issued=ago(600))


@pytest.fixture(scope="module")
def srv():
    s = Server().start()
    try:
        rows = [
            anchor_order(),
            # Jita sell competition for Radio S
            jita(1, RADIO_S, 12000.0, 5, False, minutes_ago=2),
            jita(2, RADIO_S, 13000.0, 5, False, minutes_ago=30),
            jita(3, RADIO_S, 14000.0, 5, False, minutes_ago=600),
            jita(4, RADIO_S, 15000.0, 5, False, minutes_ago=2 * 24 * 60),
            # Cheap Radio S one jump away
            perimeter(10, RADIO_S, 5000.0, 100),
            # Even cheaper, but 7 jumps away
            order(11, RADIO_S, 1000.0, 100, False, GEKUTAMI_STATION,
                  GEKUTAMI_SYSTEM, issued=ago(600)),
            # Multifrequency S: profitable spread but too little daily value
            jita(20, MULTI_S, 12000.0, 5, False, minutes_ago=600),
            perimeter(21, MULTI_S, 5000.0, 100),
        ]
        status, body = s.upload_prices(rows, market="jita")
        assert status == 200, body
        hist = history_rows(RADIO_S, 12000.0, 100_000) + history_rows(
            MULTI_S, 12000.0, 10
        )
        status, body = upload_volumes(s, hist)
        assert status == 200, body
        yield s
    finally:
        s.stop()


def haul(srv, **params):
    p = {"hub": "jita", "capacity": 1000, "shipping": 0, "include_hubs": "false"}
    p.update(params)
    return srv.get("/v1/profit/haul", params=p)


def test_haul_purchases_and_sales(srv):
    status, body = haul(srv)
    assert status == 200, body
    assert set(body["purchases"]) == {PERIMETER_NPC_NAME}
    buys = body["purchases"][PERIMETER_NPC_NAME]
    assert len(buys) == 1
    assert buys[0]["item"] == "Radio S"
    assert buys[0]["quantity"] == 100
    assert buys[0]["total"] == pytest.approx(500_000.0, **APPROX)
    assert body["cost"] == pytest.approx(500_000.0, **APPROX)

    assert set(body["sales"]) == {"Radio S"}
    sale = body["sales"]["Radio S"]
    assert sale["sell_price"] == pytest.approx(11_990.0, **APPROX)
    assert sale["total"] == 100
    assert sale["volume"] == pytest.approx(100.0, **APPROX)
    assert sale["revenue"] == pytest.approx(1_199_000.0, **APPROX)
    assert 0 < body["profit"] < 1_199_000.0 - 500_000.0


def test_haul_competition_windows(srv):
    status, body = haul(srv)
    assert status == 200, body
    comp = body["sales"]["Radio S"]["competition"]
    assert comp == {"5_minutes": 1, "1_hour": 2, "1_day": 3}


def test_haul_capacity_limits_quantity(srv):
    status, body = haul(srv, capacity=40)
    assert status == 200, body
    buys = body["purchases"][PERIMETER_NPC_NAME]
    assert buys[0]["quantity"] == 40
    assert buys[0]["total"] == pytest.approx(200_000.0, **APPROX)
    assert body["sales"]["Radio S"]["total"] == 40
    assert body["sales"]["Radio S"]["volume"] == pytest.approx(40.0, **APPROX)
    assert body["cost"] == pytest.approx(200_000.0, **APPROX)


def test_haul_max_jumps_includes_far_station(srv):
    status, body = haul(srv, max_jumps=10)
    assert status == 200, body
    names = set(body["purchases"])
    assert "Gekutami V - Moon 1 - Prompt Delivery Storage" in names


def test_haul_shipping_cost_reduces_profit(srv):
    status, free = haul(srv, shipping=0)
    assert status == 200, free
    status, paid = haul(srv, shipping=350)
    assert status == 200, paid
    assert paid["purchases"] == free["purchases"]
    assert free["profit"] - paid["profit"] == pytest.approx(350.0 * 100, abs=0.5)


def test_haul_default_shipping_is_350(srv):
    p ={"hub": "jita", "capacity": 1000, "include_hubs": "false"}
    status, default = srv.get("/v1/profit/haul", params=p)
    assert status == 200, default
    status, explicit = haul(srv, shipping=350)
    assert status == 200, explicit
    assert default["profit"] == pytest.approx(explicit["profit"], abs=0.01)


def test_haul_daily_value_threshold(srv):
    status, body = haul(srv, daily_value=0)
    assert status == 200, body
    assert "Multifrequency S" in body["sales"]
