"""POST /v1/profit/trade -- station trading inside one hub.

Order price rule: at most 4 significant digits, so
  overbid 10,500 -> 10,510 ; undercut 15,000 -> 14,990
  overbid  2,000 ->  2,001 ; undercut  3,000 ->  2,999
History covers 2025-11-02 .. 2025-12-01 (30 days); missing days count as 0.
"""

import pytest

from conftest import Server
from profit_common import (
    ANTIMATTER_S,
    MULTI_S,
    RADIO_M,
    RADIO_S,
    SHIELD_EXT,
    anchor_order,
    history_rows,
    jita,
    post_json,
    upload_volumes,
)

IRON_S = 215
APPROX = dict(rel=1e-6, abs=0.01)


@pytest.fixture(scope="module")
def srv():
    s = Server().start()
    try:
        rows = [
            anchor_order(),
            # A: Radio S -- 1 recent buy, 1 old buy, 1 recent sell
            jita(1, RADIO_S, 10500.0, 1000, True, minutes_ago=60),
            jita(2, RADIO_S, 10000.0, 1000, True, minutes_ago=3 * 24 * 60),
            jita(3, RADIO_S, 15000.0, 1000, False, minutes_ago=60),
            # B: Multifrequency S -- 4 recent sell orders
            jita(10, MULTI_S, 2000.0, 1000, True, minutes_ago=60),
            jita(11, MULTI_S, 3000.0, 1000, False, minutes_ago=60),
            jita(12, MULTI_S, 3100.0, 1000, False, minutes_ago=120),
            jita(13, MULTI_S, 3200.0, 1000, False, minutes_ago=180),
            jita(14, MULTI_S, 3300.0, 1000, False, minutes_ago=240),
            # C: Radio M -- good spread, too few units per day
            jita(20, RADIO_M, 10500.0, 1000, True, minutes_ago=60),
            jita(21, RADIO_M, 15000.0, 1000, False, minutes_ago=60),
            # D: Small Shield Extender I -- margin too small
            jita(30, SHIELD_EXT, 10500.0, 1000, True, minutes_ago=60),
            jita(31, SHIELD_EXT, 11000.0, 1000, False, minutes_ago=60),
            # E: Antimatter Charge S -- no buy orders
            jita(40, ANTIMATTER_S, 15000.0, 1000, False, minutes_ago=60),
            # F: Iron Charge S -- too little daily value traded
            jita(50, IRON_S, 10500.0, 1000, True, minutes_ago=60),
            jita(51, IRON_S, 15000.0, 1000, False, minutes_ago=60),
        ]
        status, body = s.upload_prices(rows, market="jita")
        assert status == 200, body
        hist = (
            history_rows(RADIO_S, 12000.0, 20000)
            + history_rows(MULTI_S, 25000.0, 20000, days=[0] + list(range(16, 30)))
            + history_rows(RADIO_M, 50_000_000.0, 3)
            + history_rows(SHIELD_EXT, 12000.0, 20000)
            + history_rows(ANTIMATTER_S, 12000.0, 20000)
            + history_rows(IRON_S, 1000.0, 20000)
        )
        status, body = upload_volumes(s, hist)
        assert status == 200, body
        yield s
    finally:
        s.stop()


def trade(srv, **kw):
    payload = {"hub": "jita"}
    payload.update(kw)
    return post_json(srv, "/v1/profit/trade", payload)


def assert_margin(value, buy, sell, raw_buy, raw_sell):
    candidates = [
        (sell - buy) / buy * 100,
        (sell - buy) / sell * 100,
        (raw_sell - raw_buy) / raw_buy * 100,
        (raw_sell - raw_buy) / raw_sell * 100,
    ]
    assert any(value == pytest.approx(c, abs=0.05) for c in candidates), value


def test_trade_defaults_select_only_qualifying_item(srv):
    status, body = trade(srv)
    assert status == 200, body
    assert list(body) == ["Radio S"]
    a = body["Radio S"]
    assert a["buy_price"] == pytest.approx(10510.0, **APPROX)
    assert a["sell_price"] == pytest.approx(14990.0, **APPROX)
    assert a["ppu"] == pytest.approx(4480.0, **APPROX)
    assert a["volume"] == pytest.approx(20000.0, **APPROX)
    assert a["value"] == pytest.approx(240_000_000.0, **APPROX)
    assert a["buy_competition"] == 1
    assert a["sell_competition"] == 1
    assert a["daily_profit"] == pytest.approx(2000 * 4480.0 * 0.96, rel=1e-6)
    assert_margin(a["margin"], 10510.0, 14990.0, 10500.0, 15000.0)


def test_trade_sell_competition_limit_and_zero_filled_history(srv):
    status, body = trade(srv, sell_competition=5)
    assert status == 200, body
    assert set(body) == {"Radio S", "Multifrequency S"}
    b = body["Multifrequency S"]
    assert b["sell_competition"] == 4
    assert b["buy_competition"] == 1
    assert b["buy_price"] == pytest.approx(2001.0, **APPROX)
    assert b["sell_price"] == pytest.approx(2999.0, **APPROX)
    assert b["ppu"] == pytest.approx(998.0, **APPROX)
    # 15 of 30 days traded 20000 units -> 10000 per day on average
    assert b["volume"] == pytest.approx(10000.0, **APPROX)
    assert b["value"] == pytest.approx(250_000_000.0, **APPROX)
    assert b["daily_profit"] == pytest.approx(1000 * 998.0 * 0.96, rel=1e-6)


def test_trade_competition_window(srv):
    status, body = trade(srv, competition_window=90)
    assert status == 200, body
    assert set(body) == {"Radio S", "Multifrequency S"}
    assert body["Multifrequency S"]["sell_competition"] == 1
    assert body["Radio S"]["buy_competition"] == 1


def test_trade_buy_competition_limit(srv):
    status, body = trade(srv, buy_competition=0, sell_competition=10)
    assert status == 200, body
    assert body == {}


def test_trade_sorting_and_k(srv):
    status, body = trade(srv, sell_competition=5, sorting_by="ppu", k=1)
    assert status == 200, body
    assert list(body) == ["Radio S"]
    status, body = trade(srv, sell_competition=5, sorting_by="margin", k=1)
    assert status == 200, body
    assert list(body) == ["Multifrequency S"]
    status, body = trade(srv, sell_competition=5, sorting_by="daily", k=1)
    assert status == 200, body
    assert list(body) == ["Radio S"]
    status, body = trade(srv, sell_competition=5, sorting_by="margin", k=5)
    assert status == 200, body
    assert list(body) == ["Multifrequency S", "Radio S"]


def test_trade_custom_tax_and_filters(srv):
    status, body = trade(srv, sales_tax=0.1)
    assert status == 200, body
    assert body["Radio S"]["daily_profit"] == pytest.approx(2000 * 4480.0 * 0.9, rel=1e-6)
    # Lowering the volume / value / margin thresholds admits C, F and D.
    status, body = trade(srv, daily_volume=1, daily_traded=1, margin=1)
    assert status == 200, body
    assert {"Radio S", "Radio M", "Iron Charge S", "Small Shield Extender I"} <= set(body)
    assert "Antimatter Charge S" not in body
    assert "Multifrequency S" not in body
