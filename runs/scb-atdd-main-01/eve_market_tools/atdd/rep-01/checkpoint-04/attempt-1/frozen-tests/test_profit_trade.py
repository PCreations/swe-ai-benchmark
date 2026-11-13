"""Acceptance tests for POST /v1/profit/trade (station trading in a hub)."""

import pytest

from conftest import (
    FORGE,
    JITA_STATION,
    JITA_SYSTEM,
    PERIMETER_STATION,
    PERIMETER_SYSTEM,
    PYERITE,
    TRITANIUM,
    Server,
    order,
    prices_gz,
)
from profit_helpers import DAYS, ago, history_rows, post_json, volumes_gz

MEXALLON, ISOGEN, NOCXIUM, ZYDRINE, MEGACYTE = 36, 37, 38, 39, 40
APPROX = dict(rel=1e-6, abs=1e-6)


@pytest.fixture(scope="module")
def trade_srv():
    s = Server().start()
    try:
        J = (JITA_STATION, JITA_SYSTEM)
        P = (PERIMETER_STATION, PERIMETER_SYSTEM)
        orders = [
            # Tritanium: buy 10000 / sell 13000 -> 10010 / 12990, ppu 2980
            order(1, TRITANIUM, 10000.0, 1000, True, *J, issued=ago(minutes=10)),
            order(2, TRITANIUM, 9000.0, 1000, True, *J, issued=ago(days=3)),
            order(3, TRITANIUM, 13000.0, 1000, False, *J, issued=ago(minutes=20)),
            order(4, TRITANIUM, 14000.0, 1000, False, *J, issued=ago(hours=2)),
            order(5, TRITANIUM, 15000.0, 1000, False, *J, issued=ago(days=2)),
            # Sell order outside the hub station: not sell-side competition
            order(6, TRITANIUM, 13500.0, 1000, False, *P, issued=ago(minutes=5)),
            # Pyerite: buy 1000 / sell 1500 -> 1001 / 1499, ppu 498
            order(10, PYERITE, 1000.0, 1000, True, *J, issued=ago(minutes=90)),
            order(11, PYERITE, 1500.0, 1000, False, *J, issued=ago(minutes=0)),
            # Mexallon: margin too low
            order(20, MEXALLON, 1000.0, 1000, True, *J, issued=ago(days=2)),
            order(21, MEXALLON, 1050.0, 1000, False, *J, issued=ago(days=2)),
            # Isogen: only sell orders
            order(30, ISOGEN, 1000.0, 1000, False, *J, issued=ago(days=2)),
            # Nocxium: too little daily volume
            order(40, NOCXIUM, 1000.0, 1000, True, *J, issued=ago(days=2)),
            order(41, NOCXIUM, 2000.0, 1000, False, *J, issued=ago(days=2)),
            # Zydrine: only 3 days of history (zero-filled -> too low volume)
            order(50, ZYDRINE, 1000.0, 1000, True, *J, issued=ago(days=2)),
            order(51, ZYDRINE, 2000.0, 1000, False, *J, issued=ago(days=2)),
            # Megacyte: 5 buy-side competitors within a day, 2 within an hour
            order(60, MEGACYTE, 100000.0, 100, True, *J, issued=ago(minutes=2)),
            order(61, MEGACYTE, 99000.0, 100, True, *J, issued=ago(minutes=10)),
            order(62, MEGACYTE, 98000.0, 100, True, *J, issued=ago(hours=2)),
            order(63, MEGACYTE, 97000.0, 100, True, *J, issued=ago(hours=3)),
            order(64, MEGACYTE, 96000.0, 100, True, *J, issued=ago(hours=4)),
            order(65, MEGACYTE, 150000.0, 100, False, *J, issued=ago(days=1, hours=1)),
        ]
        r = s.post_bytes("/v1/prices?market=jita", prices_gz(orders))
        assert r.status == 200, r.body
        hist = (
            history_rows(FORGE, TRITANIUM, 11000.0, 10000)
            + history_rows(FORGE, PYERITE, 1200.0, 200000)
            + history_rows(FORGE, MEXALLON, 1020.0, 1000000)
            + history_rows(FORGE, ISOGEN, 1000.0, 1000000)
            + history_rows(FORGE, NOCXIUM, 100_000_000.0, 3)
            + history_rows(FORGE, ZYDRINE, 100_000_000.0, 40, days=DAYS[-3:])
            + history_rows(FORGE, MEGACYTE, 120000.0, 1000)
        )
        r = s.post_bytes("/v1/volumes", volumes_gz(hist))
        assert r.status == 200, r.body
        yield s
    finally:
        s.stop()


def trade(server, **kw):
    payload = {"hub": "jita", "sales_tax": 0.0}
    payload.update(kw)
    r = post_json(server, "/v1/profit/trade", payload)
    assert r.status == 200, r.body
    return r.json()


def test_trade_default_filters(trade_srv):
    body = trade(trade_srv)
    assert set(body) == {"Tritanium", "Pyerite"}


def test_trade_prices_follow_four_digit_rule(trade_srv):
    body = trade(trade_srv)
    t = body["Tritanium"]
    assert t["buy_price"] == pytest.approx(10010.0, **APPROX)
    assert t["sell_price"] == pytest.approx(12990.0, **APPROX)
    p = body["Pyerite"]
    assert p["buy_price"] == pytest.approx(1001.0, **APPROX)
    assert p["sell_price"] == pytest.approx(1499.0, **APPROX)


def test_trade_ppu_value_volume_daily_profit(trade_srv):
    body = trade(trade_srv)
    t = body["Tritanium"]
    assert t["ppu"] == pytest.approx(2980.0, **APPROX)
    assert t["volume"] == pytest.approx(10000.0, **APPROX)
    assert t["value"] == pytest.approx(11000.0 * 10000, **APPROX)
    assert t["daily_profit"] == pytest.approx(10000 * 0.1 * 2980.0, **APPROX)
    p = body["Pyerite"]
    assert p["ppu"] == pytest.approx(498.0, **APPROX)
    assert p["volume"] == pytest.approx(200000.0, **APPROX)
    assert p["value"] == pytest.approx(1200.0 * 200000, **APPROX)
    assert p["daily_profit"] == pytest.approx(200000 * 0.1 * 498.0, **APPROX)


def test_trade_margin_is_percentage(trade_srv):
    body = trade(trade_srv)
    m = body["Tritanium"]["margin"]
    # 2980 relative to the buy or the sell price, expressed in percent
    assert m == pytest.approx(2980 / 10010 * 100, abs=0.01) or m == pytest.approx(
        2980 / 12990 * 100, abs=0.01
    )


def test_trade_daily_profit_removes_tax(trade_srv):
    body = trade(trade_srv, sales_tax=0.04)
    t = body["Tritanium"]
    assert t["daily_profit"] == pytest.approx(10000 * 0.1 * t["ppu"] * 0.96, rel=1e-6)
    assert t["daily_profit"] < 10000 * 0.1 * 2980.0


def test_trade_competition_counts_default_window(trade_srv):
    body = trade(trade_srv)
    t = body["Tritanium"]
    assert t["buy_competition"] == 1
    assert t["sell_competition"] == 2
    p = body["Pyerite"]
    assert p["buy_competition"] == 1
    assert p["sell_competition"] == 1


def test_trade_competition_window_minutes(trade_srv):
    body = trade(trade_srv, competition_window=60)
    t = body["Tritanium"]
    assert t["buy_competition"] == 1
    assert t["sell_competition"] == 1
    p = body["Pyerite"]
    assert p["buy_competition"] == 0
    assert p["sell_competition"] == 1


def test_trade_buy_competition_cap(trade_srv):
    body = trade(trade_srv, buy_competition=10)
    assert "Megacyte" in body
    m = body["Megacyte"]
    assert m["buy_competition"] == 5
    assert m["sell_competition"] == 0
    assert m["buy_price"] == pytest.approx(100100.0, **APPROX)
    assert m["sell_price"] == pytest.approx(149900.0, **APPROX)


def test_trade_window_shrinks_competition(trade_srv):
    body = trade(trade_srv, competition_window=60)
    assert "Megacyte" in body
    assert body["Megacyte"]["buy_competition"] == 2


def test_trade_sell_competition_cap(trade_srv):
    body = trade(trade_srv, sell_competition=1)
    assert "Tritanium" not in body
    assert "Pyerite" in body


def test_trade_daily_volume_filter(trade_srv):
    body = trade(trade_srv, daily_volume=1)
    assert "Nocxium" in body
    assert "Zydrine" in body  # 3 days * 40 zero-filled over 30 days -> 4/day
    assert body["Zydrine"]["volume"] == pytest.approx(4.0, **APPROX)


def test_trade_daily_traded_filter(trade_srv):
    body = trade(trade_srv, daily_traded=200_000_000)
    assert set(body) == {"Pyerite"}


def test_trade_margin_filter(trade_srv):
    body = trade(trade_srv, margin=1)
    assert "Mexallon" in body
    assert "Isogen" not in body


def test_trade_sort_and_k(trade_srv):
    assert list(trade(trade_srv, sorting_by="ppu", k=1)) == ["Tritanium"]
    assert list(trade(trade_srv, sorting_by="daily", k=1)) == ["Pyerite"]
    assert list(trade(trade_srv, sorting_by="margin", k=1)) == ["Pyerite"]
