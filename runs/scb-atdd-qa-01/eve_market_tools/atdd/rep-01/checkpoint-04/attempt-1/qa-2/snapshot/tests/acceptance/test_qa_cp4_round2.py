"""QA round 2 (checkpoint 4) findings.

DeepDiff convention (established in cp4 round 1): ``old_*`` is OUR response,
``new_*`` the EXPECTED one.

1. haul_jita: ``sales['Compressed Scordite']['sell_price']`` -- ours is the
   float 36.xx, expected an int. Sell prices below 1000 are whole ISK.
2. trade_jita_basic: ``Hafnium.buy_price`` -- ours is the int 7706, expected a
   float. Trade buy prices are always JSON floats.
3. trade_amarr / trade_rens: the expected Marshal entries are
   (margin 51.03, ppu 3_487_680_000) and (margin 577.79, ppu 10_485_280_000).
   Both fit one model exactly, with valid 4-significant-digit prices and the
   default 4% tax:
     Amarr: buy 8.508e9, sell 1.285e10 -> 1.285e10*0.96 - 8.508e9*1.04
     Rens:  buy 1.918e9, sell 1.300e10 -> 1.300e10*0.96 - 1.918e9*1.04
   and margin = (sell - buy) / buy (no tax). So ppu is net of sales tax on
   both legs ("sans tax" = with the tax taken out). Existing ppu assertions
   in test_profit.py / test_qa_cp4_round1.py were corrected to match.
4. reprocess_jita / reprocess_amarr / reprocess_dodixie: the totals still
   differ (bigger for one hub, smaller for others). HYPOTHESIS, not proven by
   the report: buy orders must be filled the way the market fills them. A
   buy order whose ``min_volume`` is above the quantity sold cannot take it.
5. Checkpoint 2 reproc_with_price / scrap_with_config /
   scrap_drill_with_config: the *_5pct totals differ slightly and in mixed
   directions (buy higher than ours, sell higher than ours). The station-only
   depth (cp4 round 1) is wrong. Region depth (cp3 round 2) was wrong too.
   What remains is the hub *system*, which is also where best buy/sell come
   from (cp3 round 3). Structures in the hub system can hold better buys, so
   both directions are possible.
   The cp4 round 1 test ``test_reprocess_5pct_is_hub_station_top_of_book``
   was corrected to use a book where station and system depth agree.
6. Checkpoint 2 reprocess_with_config / Pyerite quantity: our output volume
   is about 9.5% higher (63667.52 vs 58126.12), about one 1.10 skill factor.
   The report does not show which item or config was used, so this case has
   no test (see the summary).
"""
import pytest

from conftest import JITA_SYSTEM, TRITANIUM, order
from test_profit import (PERIMETER_STATION, PERIMETER_SYSTEM, PYE, TRIT, haul,
                         post_json, trade, trade_book, trade_history, ts,
                         upload_volumes, volume_row)
from test_qa_cp4_round1 import reprocess

SILVER_SCULPTURE = 17759  # scrap -> 5000 Pyerite per unit
JITA_STRUCTURE = 1035466617946


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-2)


# --------------------------------------------- 1. haul sub-1000 sell price

def test_haul_sell_price_below_1000_is_integer(server):
    book = [
        order(1, TRIT, 36.45, 10, False, issued=ts(0)),
        order(2, TRIT, 10.0, 100_000, False, location_id=PERIMETER_STATION,
              system_id=PERIMETER_SYSTEM, issued=ts(60)),
    ]
    history = [volume_row(d, TRIT, 36.0, 50_000_000) for d in range(1, 31)]
    assert server.upload_prices(book)[0] == 200
    assert upload_volumes(server, history)[0] == 200
    status, body = haul(server, shipping=0)
    assert status == 200, body
    sp = body["sales"]["Tritanium"]["sell_price"]
    assert isinstance(sp, int), body
    assert 0 < sp < 36.45, body


# ------------------------------------------------ 2. trade buy price float

def test_trade_buy_price_is_float(server):
    assert server.upload_prices(trade_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server)
    assert status == 200, body
    bp = body["Tritanium"]["buy_price"]
    assert bp == approx(10010.0)
    assert isinstance(bp, float), body


# ---------------------------------------------- 3. trade ppu net of taxes

def marshal_like_book(buy, sell):
    return [order(1, TRIT, buy, 10, True, issued=ts(5)),
            order(2, TRIT, sell, 10, False, issued=ts(0))]


@pytest.mark.parametrize("best_buy,best_sell,margin,ppu", [
    # Prices one tick away from the reference's buy/sell prices.
    (8.507e9, 1.286e10, 51.03, 3_487_680_000.0),   # trade_amarr
    (1.917e9, 1.301e10, 577.79, 10_485_280_000.0),  # trade_rens
])
def test_trade_ppu_is_net_of_sales_tax(server, best_buy, best_sell, margin, ppu):
    assert server.upload_prices(marshal_like_book(best_buy, best_sell))[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = post_json(server, "/v1/profit/trade",
                             {"hub": "jita", "sorting_by": "ppu"})  # default 4% tax
    assert status == 200, body
    item = body["Tritanium"]
    assert item["margin"] == pytest.approx(margin, abs=0.005), item
    assert item["ppu"] == approx(ppu), item
    assert item["daily_profit"] == approx(round(item["volume"] * 0.10 * ppu * 0.96, 2))


def test_trade_ppu_with_explicit_tax(server):
    assert server.upload_prices(trade_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server, sales_tax=0.08)
    assert status == 200, body
    # 12990 * 0.92 - 10010 * 1.08
    assert body["Tritanium"]["ppu"] == approx(12990 * 0.92 - 10010 * 1.08)


# ------------------------------------ 4. reprocess respects min_volume

def test_profit_reprocess_respects_buy_order_min_volume(server):
    big_min = order(3, PYE, 10.0, 100_000, True, issued=ts(2))
    big_min["min_volume"] = 10_000  # 2500 Pyerite cannot fill this order
    book = [
        order(1, SILVER_SCULPTURE, 1000.0, 1, False, issued=ts(0)),
        big_min,
        order(4, PYE, 1.0, 100_000, True, issued=ts(3)),
    ]
    assert server.upload_prices(book)[0] == 200
    status, body = post_json(server, "/v1/profit/reprocess", {
        "k": 5, "hub": "jita", "sort_by": "profit", "sales_tax": 0.0,
        "scrap_efficiency": 0.5})
    assert status == 200, body
    assert [i["item"] for i in body["items"]] == ["Silver Sculpture"], body
    item = body["items"][0]
    assert item["value"] == approx(2500.0), body
    assert item["profit"] == approx(1500.0), body
    assert body["revenue"] == approx(2500.0), body


# ---------------------------- 5. /v1/reprocess 5% depth = hub system book

def system_book():
    return [
        order(1, TRITANIUM, 5.0, 1000, False),
        order(2, TRITANIUM, 4.0, 1000, True),
        # Another location in the Jita system, with a better buy.
        order(3, TRITANIUM, 4.5, 19_000, True, location_id=JITA_STRUCTURE,
              system_id=JITA_SYSTEM),
        order(4, TRITANIUM, 6.0, 19_000, False, location_id=JITA_STRUCTURE,
              system_id=JITA_SYSTEM),
    ]


def test_reprocess_5pct_uses_hub_system_book(server):
    assert server.upload_prices(system_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(450.0), body
        assert body[section]["sell"] == approx(500.0), body
        # Buys: 20000 units, 5% = 1000 -> all at 4.5.
        assert body[section]["buy_5pct"] == approx(450.0), body
        # Sells: 20000 units, 5% = 1000 -> all at 5.0.
        assert body[section]["sell_5pct"] == approx(500.0), body
