"""POST /v1/profit/reprocess -- buy scrap, reprocess, sell to buy orders.

SDE facts (scrap metal reprocessing, portion size 1):
  Radio S          -> 8 Pyerite (+ Isogen/Nocxium/Zydrine, not bought here)
  Multifrequency S -> 4 Pyerite (+ others, not bought here)
  Radio M          -> 27 Tritanium (+ others)
At scrap_efficiency 0.5 with only Pyerite/Tritanium buy orders:
  Radio S is worth 4 Pyerite per unit, Multifrequency S 2 Pyerite per unit.
"""

import pytest

from conftest import Server
from profit_common import (
    MULTI_S,
    PYE,
    RADIO_M,
    RADIO_S,
    TRIT,
    VELDSPAR,
    jita,
    post_json,
)

APPROX = dict(rel=1e-6, abs=0.01)


def profit_reprocess(srv, **kw):
    payload = {"k": 10, "hub": "jita", "sort_by": "profit", "sales_tax": 0.0,
               "scrap_efficiency": 0.5}
    payload.update(kw)
    return post_json(srv, "/v1/profit/reprocess", payload)


def assert_roi(value, fraction):
    assert value == pytest.approx(fraction, abs=1e-3) or value == pytest.approx(
        fraction * 100, abs=0.1
    ), value


@pytest.fixture(scope="module")
def srv():
    s = Server().start()
    try:
        rows = [
            # Pyerite buy order: 10 ISK, deep
            jita(1, PYE, 10.0, 10_000_000, True),
            jita(2, PYE, 11.0, 10_000_000, False),
            # Tritanium buy order
            jita(3, TRIT, 4.0, 10_000_000, True),
            jita(4, TRIT, 5.0, 10_000_000, False),
            # Radio S: value 40/unit; 10 @ 20 profitable, 10 @ 50 not
            jita(10, RADIO_S, 20.0, 10, False),
            jita(11, RADIO_S, 50.0, 10, False),
            # Multifrequency S: value 20/unit; 100 @ 15 profitable
            jita(20, MULTI_S, 15.0, 100, False),
            # Radio M: 27 Trit * 0.5 -> ~13 Trit (~54 ISK) << 1000
            jita(30, RADIO_M, 1000.0, 10, False),
            # Veldspar: an ore, profitable but not scrap -> must be ignored
            jita(40, VELDSPAR, 0.5, 1_000_000, False),
        ]
        status, body = s.upload_prices(rows, market="jita")
        assert status == 200, body
        yield s
    finally:
        s.stop()


def test_sorted_by_profit_without_tax(srv):
    status, body = profit_reprocess(srv)
    assert status == 200, body
    names = [i["item"] for i in body["items"]]
    assert names == ["Multifrequency S", "Radio S"]
    multi, radio = body["items"]
    assert multi["quantity"] == 100
    assert multi["cost"] == pytest.approx(1500.0, **APPROX)
    assert multi["value"] == pytest.approx(2000.0, **APPROX)
    assert multi["profit"] == pytest.approx(500.0, **APPROX)
    assert multi["max_price"] == pytest.approx(15.0, **APPROX)
    assert_roi(multi["roi"], 500.0 / 1500.0)
    assert radio["quantity"] == 10
    assert radio["cost"] == pytest.approx(200.0, **APPROX)
    assert radio["value"] == pytest.approx(400.0, **APPROX)
    assert radio["profit"] == pytest.approx(200.0, **APPROX)
    assert radio["max_price"] == pytest.approx(20.0, **APPROX)
    assert_roi(radio["roi"], 1.0)
    assert body["cost"] == pytest.approx(1700.0, **APPROX)
    assert body["revenue"] == pytest.approx(2400.0, **APPROX)
    assert body["profit"] == pytest.approx(700.0, **APPROX)


def test_sorted_by_roi(srv):
    status, body = profit_reprocess(srv, sort_by="roi")
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Radio S", "Multifrequency S"]


def test_k_limits_number_of_items(srv):
    status, body = profit_reprocess(srv, k=1)
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Multifrequency S"]
    status, body = profit_reprocess(srv, k=1, sort_by="roi")
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Radio S"]


def test_only_profitable_scrap_items(srv):
    status, body = profit_reprocess(srv, k=50)
    assert status == 200, body
    names = {i["item"] for i in body["items"]}
    assert "Radio M" not in names
    assert "Veldspar" not in names
    assert len(body["items"]) == 2


def test_sales_tax_applies_to_buying_and_selling(srv):
    status, body = profit_reprocess(srv, sales_tax=0.04)
    assert status == 200, body
    by = {i["item"]: i for i in body["items"]}
    # Radio S: 400 * 0.96 - 200 * 1.04 = 176
    assert by["Radio S"]["quantity"] == 10
    assert by["Radio S"]["cost"] == pytest.approx(200.0, **APPROX)
    assert by["Radio S"]["profit"] == pytest.approx(176.0, **APPROX)
    # Multifrequency S: 2000 * 0.96 - 1500 * 1.04 = 360
    assert by["Multifrequency S"]["profit"] == pytest.approx(360.0, **APPROX)
    assert body["cost"] == pytest.approx(1700.0, **APPROX)
    assert body["profit"] == pytest.approx(536.0, **APPROX)


def test_respects_buy_order_volume():
    s = Server().start()
    try:
        rows = [
            # Only 20 Pyerite can be sold -> only 5 Radio S are worth buying
            jita(1, PYE, 10.0, 20, True),
            jita(10, RADIO_S, 20.0, 10, False),
        ]
        status, body = s.upload_prices(rows, market="jita")
        assert status == 200, body
        status, body = profit_reprocess(s)
        assert status == 200, body
        assert len(body["items"]) == 1
        item = body["items"][0]
        assert item["item"] == "Radio S"
        assert item["quantity"] == 5
        assert item["cost"] == pytest.approx(100.0, **APPROX)
        assert item["value"] == pytest.approx(200.0, **APPROX)
        assert item["profit"] == pytest.approx(100.0, **APPROX)
        assert item["max_price"] == pytest.approx(20.0, **APPROX)
    finally:
        s.stop()


def test_no_profitable_items_returns_empty_list():
    s = Server().start()
    try:
        rows = [
            jita(1, PYE, 10.0, 1000, True),
            jita(10, RADIO_S, 500.0, 10, False),
        ]
        status, body = s.upload_prices(rows, market="jita")
        assert status == 200, body
        status, body = profit_reprocess(s)
        assert status == 200, body
        assert body["items"] == []
    finally:
        s.stop()
