"""Checkpoint 4: POST /v1/volumes and the profit-finding endpoints.

Scenarios are built so that the expected numbers do not depend on ambiguous
details (tax representation, margin formula): where exact numbers are checked
the sales tax is set to 0, and price-step checks use round prices.

SDE facts used: Radio S (239) reprocesses into 8 Pyerite, 3 Isogen,
1 Nocxium, 1 Zydrine per unit (portion size 1); Tritanium (34) and Pyerite (35)
are 0.01 m3; Perimeter (30000144) is 1 jump from Jita; Gekutami (30000149)
is 7 jumps from Jita.
"""
import datetime
import json

import pytest

from conftest import (FORGE, PERIMETER_STATION, PERIMETER_SYSTEM, _gz_csv,
                      order)

TRITANIUM, PYERITE, ISOGEN = 34, 35, 37
RADIO_S = 239
GEKUTAMI_STATION, GEKUTAMI_SYSTEM = 60000274, 30000149

VOLUME_COLUMNS = ["date", "region_id", "type_id", "average", "highest",
                  "lowest", "count", "volume"]

# Effective timestamp for all scenarios: the latest `issued` in the upload.
T = datetime.datetime(2025, 12, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)


def at(minutes_before):
    return (T - datetime.timedelta(minutes=minutes_before)).strftime("%Y-%m-%dT%H:%M:%SZ")


def history(type_id, average, volume, region_id=FORGE):
    """32 consecutive full days (2025-10-31 .. 2025-12-01): any 30-day window is full."""
    rows = []
    d = datetime.date(2025, 10, 31)
    while d <= datetime.date(2025, 12, 1):
        rows.append({"date": d.isoformat(), "region_id": region_id,
                     "type_id": type_id, "average": average, "highest": average,
                     "lowest": average, "count": 100, "volume": volume})
        d += datetime.timedelta(days=1)
    return rows


def upload_volumes(client, rows):
    return client.post_bytes("/v1/volumes", _gz_csv(VOLUME_COLUMNS, rows))


def post_json(client, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return client.request("POST", path, data=json.dumps(payload).encode("utf-8"),
                          headers=h)


def ok(r, status=200):
    assert r.status == status, r.body
    return r.json()


# ---------------------------------------------------------------- volumes
def test_volumes_upload_counts_rows(server):
    rows = history(TRITANIUM, 5.0, 1000) + history(PYERITE, 10.0, 500)[:5]
    d = ok(upload_volumes(server, rows))
    assert d == {"status": "VOLUME_UPDATED", "count": len(rows)}


def test_volumes_upload_with_missing_days(server):
    rows = history(TRITANIUM, 5.0, 1000)[::3]
    d = ok(upload_volumes(server, rows))
    assert d["status"] == "VOLUME_UPDATED"
    assert d["count"] == len(rows)


# ---------------------------------------------------------- profit/reprocess
def reprocess_orders():
    return [
        # Radio S on sale at the hub: 5 @100, 5 @300, 5 @500
        order(1, RADIO_S, False, 100.0, 5, issued=at(0)),
        order(2, RADIO_S, False, 300.0, 5, issued=at(10)),
        order(3, RADIO_S, False, 500.0, 5, issued=at(20)),
        # Pyerite bought at 50 (plenty of volume)
        order(10, PYERITE, True, 50.0, 100000, issued=at(30)),
    ]


def profit_reprocess(client, **over):
    body = {"k": 5, "hub": "Jita", "sort_by": "profit", "sales_tax": 0.0,
            "scrap_efficiency": 1.0}
    body.update(over)
    return post_json(client, "/v1/profit/reprocess", body)


def test_profit_reprocess_buys_only_profitable_sell_orders(server):
    ok(server.upload_orders(reprocess_orders()))
    d = ok(profit_reprocess(server))
    # Each Radio S -> 8 Pyerite @50 = 400 ISK: orders at 100 and 300 are
    # profitable, the one at 500 is not.
    assert len(d["items"]) == 1
    it = d["items"][0]
    assert it["item"] == "Radio S"
    assert it["quantity"] == 10
    assert it["cost"] == pytest.approx(2000.0)
    assert it["value"] == pytest.approx(4000.0)
    assert it["profit"] == pytest.approx(2000.0)
    assert it["max_price"] == pytest.approx(300.0)
    assert d["cost"] == pytest.approx(2000.0)
    assert d["revenue"] == pytest.approx(4000.0)
    assert d["profit"] == pytest.approx(2000.0)


def test_profit_reprocess_respects_buy_order_volume(server):
    rows = reprocess_orders()[:3] + [
        # Only 40 Pyerite wanted at 50 (= 5 Radio S); the rest only at 10/unit,
        # which makes further Radio S (80 ISK of output) unprofitable.
        order(10, PYERITE, True, 50.0, 40, issued=at(30)),
        order(11, PYERITE, True, 10.0, 100000, issued=at(30)),
    ]
    ok(server.upload_orders(rows))
    d = ok(profit_reprocess(server))
    assert len(d["items"]) == 1
    it = d["items"][0]
    assert it["quantity"] == 5
    assert it["cost"] == pytest.approx(500.0)
    assert it["value"] == pytest.approx(2000.0)
    assert it["max_price"] == pytest.approx(100.0)


def test_profit_reprocess_sales_tax_reduces_profit(server):
    ok(server.upload_orders(reprocess_orders()))
    d = ok(profit_reprocess(server, sales_tax=0.04))
    assert d["items"], d
    assert d["cost"] <= 2000.0 + 1e-6
    assert d["profit"] < d["revenue"] - d["cost"]
    for it in d["items"]:
        assert it["profit"] < it["value"] - it["cost"]


def test_profit_reprocess_nothing_profitable_returns_empty(server):
    rows = [order(1, RADIO_S, False, 1000.0, 5, issued=at(0)),
            order(10, PYERITE, True, 50.0, 100000, issued=at(30))]
    ok(server.upload_orders(rows))
    d = ok(profit_reprocess(server))
    assert d["items"] == []


def test_profit_reprocess_only_considers_hub_station(server):
    rows = [order(1, RADIO_S, False, 100.0, 5, location_id=PERIMETER_STATION,
                  system_id=PERIMETER_SYSTEM, issued=at(0)),
            order(10, PYERITE, True, 50.0, 100000, issued=at(30))]
    ok(server.upload_orders(rows))
    d = ok(profit_reprocess(server))
    assert d["items"] == []


# --------------------------------------------------------------- profit/haul
def haul_orders():
    return [
        # Cheap Tritanium one jump away
        order(1, TRITANIUM, False, 5000.0, 100, location_id=PERIMETER_STATION,
              system_id=PERIMETER_SYSTEM, issued=at(600)),
        # Jita sell-side: lowest 12,000 -> list at 11,990. Ages vs T:
        # 0 min, 30 min, 120 min, 3 days.
        order(10, TRITANIUM, False, 12000.0, 10, issued=at(0)),
        order(11, TRITANIUM, False, 13000.0, 10, issued=at(30)),
        order(12, TRITANIUM, False, 14000.0, 10, issued=at(120)),
        order(13, TRITANIUM, False, 15000.0, 10, issued=at(3 * 24 * 60)),
    ]


def haul(client, **over):
    params = {"hub": "Jita", "capacity": 1000, "shipping": 350, "max_jumps": 5,
              "margin": 20, "include_hubs": "false", "daily_value": 1000000,
              "optimize": "profit"}
    params.update(over)
    return client.get("/v1/profit/haul", params)


def haul_setup(server, rows=None):
    ok(server.upload_orders(rows if rows is not None else haul_orders()))
    ok(upload_volumes(server, history(TRITANIUM, 12000.0, 10000)))


def test_profit_haul_basic_plan(server):
    haul_setup(server)
    d = ok(haul(server))
    station = "Perimeter VI - Ytiri Storage"
    assert list(d["purchases"]) == [station]
    purchases = d["purchases"][station]
    assert len(purchases) == 1
    assert purchases[0]["item"] == "Tritanium"
    assert purchases[0]["quantity"] == 100
    assert purchases[0]["total"] == pytest.approx(500000.0)
    assert list(d["sales"]) == ["Tritanium"]
    s = d["sales"]["Tritanium"]
    assert s["sell_price"] == pytest.approx(11990.0)
    assert s["total"] == 100
    assert s["volume"] == pytest.approx(1.0)
    assert s["revenue"] == pytest.approx(1199000.0)
    assert d["cost"] == pytest.approx(500000.0)
    assert d["revenue"] == pytest.approx(1199000.0)
    # default 4% sales tax and 350 ISK/m3 shipping reduce the profit
    assert 0 < d["profit"] < 1199000.0 - 500000.0


def test_profit_haul_competition_buckets(server):
    haul_setup(server)
    d = ok(haul(server))
    comp = d["sales"]["Tritanium"]["competition"]
    assert comp == {"5_minutes": 1, "1_hour": 2, "1_day": 3}


def test_profit_haul_respects_capacity(server):
    haul_setup(server)
    d = ok(haul(server, capacity=0.5))
    s = d["sales"]["Tritanium"]
    assert s["total"] == 50
    assert s["volume"] == pytest.approx(0.5)
    p = d["purchases"]["Perimeter VI - Ytiri Storage"][0]
    assert p["quantity"] == 50
    assert p["total"] == pytest.approx(250000.0)


def test_profit_haul_respects_max_jumps(server):
    rows = haul_orders()
    rows[0] = order(1, TRITANIUM, False, 5000.0, 100, location_id=GEKUTAMI_STATION,
                    system_id=GEKUTAMI_SYSTEM, issued=at(600))
    haul_setup(server, rows)
    d = ok(haul(server, max_jumps=5))
    assert d["purchases"] == {}
    assert d["sales"] == {}


def test_profit_haul_daily_value_filter(server):
    haul_setup(server)
    # daily value is 120M ISK; require 1T
    d = ok(haul(server, daily_value=10**12))
    assert d["purchases"] == {}
    assert d["sales"] == {}


def test_profit_haul_margin_filter(server):
    rows = haul_orders()
    rows[0] = order(1, TRITANIUM, False, 11500.0, 100, location_id=PERIMETER_STATION,
                    system_id=PERIMETER_SYSTEM, issued=at(600))
    haul_setup(server, rows)
    d = ok(haul(server))
    assert d["sales"] == {}


# -------------------------------------------------------------- profit/trade
def trade_orders():
    return [
        # Tritanium: buy 10,000 / sell 15,000 at Jita
        order(1, TRITANIUM, True, 10000.0, 100, issued=at(0)),
        order(2, TRITANIUM, True, 9000.0, 100, issued=at(10)),
        order(3, TRITANIUM, False, 15000.0, 100, issued=at(2 * 24 * 60)),
        order(4, TRITANIUM, False, 16000.0, 100, issued=at(3 * 24 * 60)),
        # Pyerite: buy 1,000 / sell 1,500 at Jita (smaller ppu)
        order(10, PYERITE, True, 1000.0, 100, issued=at(5 * 24 * 60)),
        order(11, PYERITE, False, 1500.0, 100, issued=at(5 * 24 * 60)),
    ]


def trade(client, **over):
    body = {"hub": "Jita", "margin": 20, "sorting_by": "ppu", "k": 5,
            "daily_traded": 1000000, "daily_volume": 5,
            "competition_window": 1440, "buy_competition": 3,
            "sell_competition": 3, "sales_tax": 0.0}
    body.update(over)
    return post_json(client, "/v1/profit/trade", body)


def trade_setup(server, pyerite_volume=10000):
    ok(server.upload_orders(trade_orders()))
    ok(upload_volumes(server, history(TRITANIUM, 12000.0, 10000)
                      + history(PYERITE, 1200.0, pyerite_volume)))


def test_profit_trade_item_fields(server):
    trade_setup(server)
    d = ok(trade(server))
    t = d["Tritanium"]
    assert t["buy_price"] == pytest.approx(10010.0)
    assert t["sell_price"] == pytest.approx(14990.0)
    # ppu / margin use the raw best orders (QA round 3, see test_cp4_qa_round3.py)
    assert t["ppu"] == pytest.approx(5000.0)
    assert t["volume"] == pytest.approx(10000.0)
    assert t["value"] == pytest.approx(120000000.0)
    assert t["daily_profit"] == pytest.approx(1000 * 5000.0)
    assert t["buy_competition"] == 2
    assert t["sell_competition"] == 0
    assert t["margin"] > 20


def test_profit_trade_sorted_by_ppu_and_k(server):
    trade_setup(server)
    d = ok(trade(server, k=5))
    assert list(d) == ["Tritanium", "Pyerite"]
    d = ok(trade(server, k=1))
    assert list(d) == ["Tritanium"]


def test_profit_trade_daily_profit_with_tax(server):
    trade_setup(server)
    d = ok(trade(server, sales_tax=0.04))
    assert d["Tritanium"]["daily_profit"] == pytest.approx(
        1000 * (15000 * 0.96 - 10000 * 1.04) * 0.96)


def test_profit_trade_buy_competition_filter(server):
    trade_setup(server)
    d = ok(trade(server, buy_competition=1))
    assert "Tritanium" not in d
    assert "Pyerite" in d


def test_profit_trade_competition_window(server):
    trade_setup(server)
    d = ok(trade(server, competition_window=5))
    # Only the order issued at T is within 5 minutes.
    assert d["Tritanium"]["buy_competition"] == 1
    d = ok(trade(server, competition_window=4 * 24 * 60))
    assert d["Tritanium"]["sell_competition"] == 2


def test_profit_trade_daily_volume_filter(server):
    trade_setup(server, pyerite_volume=2)
    d = ok(trade(server))
    assert "Tritanium" in d
    assert "Pyerite" not in d


def test_profit_trade_requires_both_sides(server):
    rows = trade_orders() + [order(20, ISOGEN, False, 1500.0, 100, issued=at(60))]
    ok(server.upload_orders(rows))
    ok(upload_volumes(server, history(TRITANIUM, 12000.0, 10000)
                      + history(PYERITE, 1200.0, 10000)
                      + history(ISOGEN, 1200.0, 10000)))
    d = ok(trade(server))
    assert "Isogen" not in d


def test_profit_trade_tiebreak_alphabetical(server):
    rows = [
        order(1, TRITANIUM, True, 1000.0, 100, issued=at(0)),
        order(2, TRITANIUM, False, 1500.0, 100, issued=at(0)),
        order(3, PYERITE, True, 1000.0, 100, issued=at(0)),
        order(4, PYERITE, False, 1500.0, 100, issued=at(0)),
    ]
    ok(server.upload_orders(rows))
    ok(upload_volumes(server, history(TRITANIUM, 1200.0, 10000)
                      + history(PYERITE, 1200.0, 10000)))
    d = ok(trade(server, k=1))
    assert list(d) == ["Pyerite"]
