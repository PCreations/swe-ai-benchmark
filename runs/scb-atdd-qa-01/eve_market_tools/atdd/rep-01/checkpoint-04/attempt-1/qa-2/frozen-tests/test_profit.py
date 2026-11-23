"""Acceptance tests for checkpoint 4: /v1/volumes and the /v1/profit/* endpoints."""
import datetime as dt
import json

import pytest

from conftest import JITA_STATION, JITA_SYSTEM, PERIMETER_SYSTEM, FORGE, _gz_csv, order

VOLUME_COLUMNS = ["date", "region_id", "type_id", "average", "highest",
                  "lowest", "count", "volume"]

PERIMETER_STATION = 60000358  # "Perimeter VI - Ytiri Storage" (1 jump from Jita)
PERIMETER_STATION_NAME = "Perimeter VI - Ytiri Storage"

RADIO_S, RADIO_M = 239, 247          # scrap: Radio S -> 8 Pyerite, Radio M -> 13 Mexallon
VELDSPAR = 1230
TRIT, PYE, MEX, ISO, NOC = 34, 35, 36, 37, 38

# Effective timestamp T = the latest issued order of every fixture book.
T = dt.datetime(2025, 11, 30, 12, 0, 0)


def ts(minutes_before=0):
    return (T - dt.timedelta(minutes=minutes_before)).strftime("%Y-%m-%dT%H:%M:%SZ")


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-2)


def post_json(server, path, payload):
    return server.request("POST", path, body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


def volume_row(day, type_id, average, volume, region=FORGE):
    return {"date": f"2025-11-{day:02d}", "region_id": region, "type_id": type_id,
            "average": average, "highest": average, "lowest": average,
            "count": 10, "volume": volume}


def upload_volumes(server, rows):
    return server.post_bytes("/v1/volumes", _gz_csv(VOLUME_COLUMNS, rows))


# ------------------------------------------------------------------ volumes

def test_volume_upload_reports_row_count(server):
    rows = [volume_row(d, TRIT, 704.9 + d, 1_000_000 + d) for d in range(1, 6)]
    status, body = upload_volumes(server, rows)
    assert status == 200, body
    assert body == {"status": "VOLUME_UPDATED", "count": 5}


# ------------------------------------------------------- profit/reprocess

def reprocess_book():
    return [
        # Radio S: 10 cheap units, then an unprofitable wall.
        order(1, RADIO_S, 90.0, 5, False, issued=ts(0)),
        order(2, RADIO_S, 100.0, 5, False, issued=ts(1)),
        order(3, RADIO_S, 500.0, 100, False, issued=ts(2)),
        # Radio M: 10 units at 300, then an unprofitable wall.
        order(4, RADIO_M, 300.0, 10, False, issued=ts(3)),
        order(5, RADIO_M, 2000.0, 100, False, issued=ts(4)),
        # Material buy orders.
        order(6, PYE, 100.0, 1_000_000, True, issued=ts(5)),
        order(7, MEX, 100.0, 1_000_000, True, issued=ts(6)),
    ]


def profit_reprocess(server, **overrides):
    payload = {"k": 5, "hub": "jita", "sort_by": "profit", "sales_tax": 0.0,
               "scrap_efficiency": 0.5}
    payload.update(overrides)
    return post_json(server, "/v1/profit/reprocess", payload)


def test_profit_reprocess_items_and_totals(server):
    assert server.upload_prices(reprocess_book())[0] == 200
    status, body = profit_reprocess(server)
    assert status == 200, body
    items = {i["item"]: i for i in body["items"]}
    assert set(items) == {"Radio S", "Radio M"}, body
    rs, rm = items["Radio S"], items["Radio M"]
    # Radio S: 10 units cost 5*90 + 5*100 = 950 -> 40 Pyerite * 100.
    assert rs["quantity"] == 10
    assert rs["cost"] == approx(950.0)
    assert rs["value"] == approx(4000.0)
    assert rs["profit"] == approx(3050.0)
    assert rs["max_price"] == approx(100.0)
    # Radio M: 10 units at 300 -> floor(10*13*0.5)=65 Mexallon * 100.
    assert rm["quantity"] == 10
    assert rm["cost"] == approx(3000.0)
    assert rm["value"] == approx(6500.0)
    assert rm["profit"] == approx(3500.0)
    assert rm["max_price"] == approx(300.0)
    assert rs["roi"] > rm["roi"] > 0
    assert body["cost"] == approx(3950.0)
    assert body["revenue"] == approx(10500.0)
    assert body["profit"] == approx(6550.0)


def test_profit_reprocess_sorting_and_k(server):
    assert server.upload_prices(reprocess_book())[0] == 200
    status, body = profit_reprocess(server, sort_by="profit")
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Radio M", "Radio S"]
    status, body = profit_reprocess(server, sort_by="roi")
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Radio S", "Radio M"]
    status, body = profit_reprocess(server, sort_by="profit", k=1)
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Radio M"]


def test_profit_reprocess_applies_sales_tax_on_buy_and_sell(server):
    book = [o for o in reprocess_book() if o["type_id"] in (RADIO_S, PYE)]
    assert server.upload_prices(book)[0] == 200
    status, body = profit_reprocess(server, sales_tax=0.1)
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Radio S"]
    item = body["items"][0]
    assert item["quantity"] == 10
    assert item["cost"] == approx(950.0)
    # 4000 * (1 - 0.1) - 950 * (1 + 0.1)
    assert item["profit"] == approx(2555.0)
    assert body["cost"] == approx(950.0)
    assert body["profit"] == approx(2555.0)


def test_profit_reprocess_respects_buy_order_volume(server):
    book = [
        order(1, RADIO_S, 100.0, 50, False, issued=ts(0)),
        order(2, PYE, 100.0, 40, True, issued=ts(1)),  # only 40 Pyerite wanted
    ]
    assert server.upload_prices(book)[0] == 200
    status, body = profit_reprocess(server)
    assert status == 200, body
    assert len(body["items"]) == 1
    assert body["items"][0]["quantity"] == 10
    assert body["items"][0]["value"] == approx(4000.0)
    assert body["revenue"] == approx(4000.0)


def test_profit_reprocess_ignores_non_scrap(server):
    # Veldspar (ore) would be very profitable to reprocess but only scrap counts.
    book = [
        order(1, VELDSPAR, 1.0, 1_000_000, False, issued=ts(0)),
        order(2, TRIT, 1000.0, 1_000_000, True, issued=ts(1)),
    ]
    assert server.upload_prices(book)[0] == 200
    status, body = profit_reprocess(server)
    assert status == 200, body
    assert body["items"] == []


def test_profit_reprocess_nothing_profitable(server):
    book = [
        order(1, RADIO_S, 1000.0, 50, False, issued=ts(0)),
        order(2, PYE, 1.0, 1000, True, issued=ts(1)),
    ]
    assert server.upload_prices(book)[0] == 200
    status, body = profit_reprocess(server)
    assert status == 200, body
    assert body["items"] == []


# ------------------------------------------------------------ profit/haul

def haul_book():
    return [
        # Destination hub (Jita station) sell orders with different ages.
        order(1, TRIT, 12000.0, 10, False, issued=ts(0)),
        order(2, TRIT, 13000.0, 10, False, issued=ts(30)),
        order(3, TRIT, 14000.0, 10, False, issued=ts(180)),
        order(4, TRIT, 15000.0, 10, False, issued=ts(2 * 24 * 60)),
        # Cheap source 1 jump away.
        order(5, TRIT, 5000.0, 1000, False, location_id=PERIMETER_STATION,
              system_id=PERIMETER_SYSTEM, issued=ts(10 * 24 * 60)),
    ]


def haul_history():
    # 2.4B traded every day of the 30-day window.
    return [volume_row(d, TRIT, 12000.0, 200_000) for d in range(1, 31)]


def haul(server, **params):
    query = {"hub": "jita", "capacity": 1000, "include_hubs": "false",
             "optimize": "profit"}
    query.update(params)
    return server.get("/v1/profit/haul", params=query)


def test_haul_buys_nearby_and_undercuts_hub(server):
    assert server.upload_prices(haul_book())[0] == 200
    assert upload_volumes(server, haul_history())[0] == 200
    status, body = haul(server)
    assert status == 200, body
    assert list(body["purchases"]) == [PERIMETER_STATION_NAME], body
    purchases = body["purchases"][PERIMETER_STATION_NAME]
    assert len(purchases) == 1
    assert purchases[0]["item"] == "Tritanium"
    assert purchases[0]["quantity"] == 1000
    assert purchases[0]["total"] == approx(5_000_000.0)
    sale = body["sales"]["Tritanium"]
    assert sale["sell_price"] == approx(11990.0)  # 4 significant digits undercut
    assert sale["total"] == 1000
    assert sale["volume"] == approx(10.0)
    assert sale["revenue"] == approx(11_990_000.0)
    assert body["cost"] == approx(5_000_000.0)
    assert body["revenue"] == approx(11_990_000.0)
    assert 0 < body["profit"] < 11_990_000.0 - 5_000_000.0


def test_haul_sell_competition_windows(server):
    assert server.upload_prices(haul_book())[0] == 200
    assert upload_volumes(server, haul_history())[0] == 200
    status, body = haul(server)
    assert status == 200, body
    assert body["sales"]["Tritanium"]["competition"] == {
        "5_minutes": 1, "1_hour": 2, "1_day": 3}


def test_haul_respects_capacity(server):
    assert server.upload_prices(haul_book())[0] == 200
    assert upload_volumes(server, haul_history())[0] == 200
    status, body = haul(server, capacity=5)
    assert status == 200, body
    purchases = body["purchases"][PERIMETER_STATION_NAME]
    assert purchases[0]["quantity"] == 500
    assert body["sales"]["Tritanium"]["total"] == 500
    assert body["sales"]["Tritanium"]["volume"] == approx(5.0)


def test_haul_respects_max_jumps(server):
    assert server.upload_prices(haul_book())[0] == 200
    assert upload_volumes(server, haul_history())[0] == 200
    status, body = haul(server, max_jumps=0)
    assert status == 200, body
    assert body["purchases"] == {}
    assert body["sales"] == {}


def test_haul_respects_daily_value(server):
    assert server.upload_prices(haul_book())[0] == 200
    assert upload_volumes(server, haul_history())[0] == 200
    status, body = haul(server, daily_value=10_000_000_000)
    assert status == 200, body
    assert body["purchases"] == {}
    assert body["sales"] == {}


# ----------------------------------------------------------- profit/trade

def trade_book():
    return [
        # Tritanium: tradeable.
        order(1, TRIT, 10000.0, 1000, True, issued=ts(10)),
        order(2, TRIT, 9000.0, 1000, True, issued=ts(3 * 24 * 60)),
        order(3, TRIT, 13000.0, 1000, False, issued=ts(0)),
        order(4, TRIT, 14000.0, 1000, False, issued=ts(120)),
        order(5, TRIT, 15000.0, 1000, False, issued=ts(5 * 24 * 60)),
        # Pyerite: margin too small.
        order(10, PYE, 10000.0, 1000, True, issued=ts(10)),
        order(11, PYE, 10100.0, 1000, False, issued=ts(10)),
        # Mexallon: no buy orders.
        order(20, MEX, 13000.0, 1000, False, issued=ts(10)),
        # Isogen: too much sell competition (4 recent sell orders).
        order(30, ISO, 10000.0, 1000, True, issued=ts(10)),
        order(31, ISO, 13000.0, 1000, False, issued=ts(1)),
        order(32, ISO, 13100.0, 1000, False, issued=ts(2)),
        order(33, ISO, 13200.0, 1000, False, issued=ts(3)),
        order(34, ISO, 13300.0, 1000, False, issued=ts(4)),
        # Nocxium: good spread but too few units sold.
        order(40, NOC, 10000.0, 1000, True, issued=ts(10)),
        order(41, NOC, 13000.0, 1000, False, issued=ts(10)),
    ]


def trade_history():
    rows = []
    for d in range(2, 31, 2):  # 15 traded days out of 30 -> zero filled
        for tid in (TRIT, PYE, MEX, ISO):
            rows.append(volume_row(d, tid, 12000.0, 20_000))
        rows.append(volume_row(d, NOC, 12000.0, 2))
    return rows


def trade(server, **overrides):
    payload = {"hub": "jita", "sorting_by": "ppu", "sales_tax": 0.04}
    payload.update(overrides)
    return post_json(server, "/v1/profit/trade", payload)


def test_trade_filters_and_reports_item(server):
    assert server.upload_prices(trade_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server)
    assert status == 200, body
    assert set(body) == {"Tritanium"}, body
    item = body["Tritanium"]
    assert item["buy_price"] == approx(10010.0)
    assert item["sell_price"] == approx(12990.0)
    assert item["buy_competition"] == 1
    assert item["sell_competition"] == 2
    assert item["volume"] == approx(10_000.0)
    assert item["value"] == approx(120_000_000.0)
    # QA cp4 round 2: ppu is net of sales tax on both legs:
    # 12990 * 0.96 - 10010 * 1.04 = 2060 (was 2980, the untaxed spread).
    assert item["ppu"] == approx(2060.0)
    assert item["margin"] > 20
    assert item["daily_profit"] == approx(item["volume"] * 0.10 * item["ppu"] * 0.96)


def test_trade_competition_window(server):
    assert server.upload_prices(trade_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server, competition_window=60)
    assert status == 200, body
    assert body["Tritanium"]["buy_competition"] == 1
    assert body["Tritanium"]["sell_competition"] == 1


def test_trade_sorting_and_k(server):
    book = trade_book() + [
        order(50, MEX, 20000.0, 1000, True, issued=ts(10)),
        order(51, MEX, 26000.0, 1000, False, issued=ts(10)),
    ]
    book = [o for o in book if o["order_id"] != 20]
    assert server.upload_prices(book)[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server)
    assert status == 200, body
    assert set(body) == {"Tritanium", "Mexallon"}, body
    # QA cp4 round 2: 25990 * 0.96 - 20010 * 1.04 (was 5980, untaxed).
    assert body["Mexallon"]["ppu"] == approx(4140.0)
    status, body = trade(server, k=1)
    assert status == 200, body
    assert set(body) == {"Mexallon"}, body


def test_trade_ties_broken_alphabetically(server):
    book = trade_book() + [
        order(50, MEX, 10000.0, 1000, True, issued=ts(10)),
        order(51, MEX, 13000.0, 1000, False, issued=ts(10)),
    ]
    book = [o for o in book if o["order_id"] != 20]
    assert server.upload_prices(book)[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server, k=1)
    assert status == 200, body
    assert set(body) == {"Mexallon"}, body  # same ppu as Tritanium; M < T
