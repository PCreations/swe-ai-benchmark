"""QA round 3 (checkpoint 4) findings.

DeepDiff convention (established in cp4 round 1): ``old_*`` is OUR response,
``new_*`` the EXPECTED one.

1. haul_jita: ``sales['Intact Shield Emitter']['revenue']`` -- ours is an int
   (whole sell price x whole quantity, ``round()`` keeps it an int), expected
   a float. Haul revenue is always a JSON float.
2. trade_jita_basic: ``Hafnium.sell_price`` -- ours is the int 12680,
   expected a float. Trade sell prices are always JSON floats, like trade buy
   prices (cp4 round 2).
3. trade_amarr / trade_rens: DeepDiff reports a ``values_changed`` on the
   *root*. DeepDiff >= 8 does that when most keys of two dicts differ
   (``threshold_to_diff_deeper``), e.g. when our answer is ``{}`` while
   the expected one is ``{"Marshal": ...}``. The Marshal margin/ppu already
   match our model (cp4 round 2), so the item is dropped by a filter rather
   than mispriced. Jita, the region of the history example in the spec,
   works. HYPOTHESIS: the volume history QA uploads is The Forge only, and
   the reference looks history up by item, not by the hub's region. We
   look it up only in the hub's region (Domain for Amarr, Heimatar for Rens),
   find nothing, and every item fails the daily volume/value filters.
   The test sends Forge-only history and trades in Amarr.

Not reproduced (no test), see the summary for the reasoning:
- reprocess_jita / reprocess_amarr / reprocess_dodixie totals.
- checkpoint 2 *_5pct totals and reprocess_with_config Pyerite quantity.
"""
import pytest

from conftest import AMARR_STATION, AMARR_SYSTEM, order
from test_profit import (TRIT, haul, haul_book, haul_history, trade, trade_book,
                         trade_history, ts, upload_volumes, volume_row)


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-2)


# ------------------------------------------------- 1. haul revenue is float

def test_haul_revenue_is_float(server):
    assert server.upload_prices(haul_book())[0] == 200
    assert upload_volumes(server, haul_history())[0] == 200
    status, body = haul(server)
    assert status == 200, body
    sale = body["sales"]["Tritanium"]
    assert sale["sell_price"] == 11990
    rev = sale["revenue"]
    assert rev == approx(sale["total"] * 11990.0), body
    assert isinstance(rev, float), body


# -------------------------------------------- 2. trade sell price is float

def test_trade_sell_price_is_float(server):
    assert server.upload_prices(trade_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server)
    assert status == 200, body
    sp = body["Tritanium"]["sell_price"]
    assert sp == approx(12990.0)
    assert isinstance(sp, float), body


# ------------------------- 3. trade outside The Forge with Forge history

def test_trade_amarr_uses_item_history_from_upload(server):
    book = [
        order(1, TRIT, 10000.0, 1000, True, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM, issued=ts(10)),
        order(2, TRIT, 13000.0, 1000, False, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM, issued=ts(0)),
    ]
    # Forge-region history only (region_id 10000002, as in the spec example).
    history = [volume_row(d, TRIT, 12000.0, 20_000) for d in range(1, 31)]
    assert server.upload_prices(book)[0] == 200
    assert upload_volumes(server, history)[0] == 200
    status, body = trade(server, hub="amarr")
    assert status == 200, body
    assert set(body) == {"Tritanium"}, body
    item = body["Tritanium"]
    assert item["volume"] == approx(20_000.0), item
    assert item["value"] == approx(240_000_000.0), item
    assert item["buy_price"] == approx(10010.0), item
    assert item["sell_price"] == approx(12990.0), item
    assert item["ppu"] == approx(12990 * 0.96 - 10010 * 1.04), item
