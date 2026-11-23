"""QA round 1 (profit checkpoint): JSON number types in haul / trade responses.

QA compares responses with an exact diff that also checks numeric types.

* haul_jita: `sales[<item>]["sell_price"]` - QA expects an integer JSON
  number where we send a float (e.g. 11990 vs 11990.0). With the 4-digit
  pricing rule, a price of 1,000 ISK or more is always a whole number of ISK
  (12,000 -> 11,990), so QA expects it serialized as an integer.
* trade_amarr / trade_jita_basic / trade_rens: `buy_competition` and
  `sell_competition` - QA's expected values are floats (0.0, 1.0) where we
  send integers (0, 1). The count is still the same number.

The reprocess, checkpoint 2 and checkpoint 3 regressions in the report only
show totals from QA's own market data; they are not reproduced here.
"""
import pytest

from test_profit import haul, haul_setup, ok, trade, trade_setup


def test_haul_whole_sell_price_is_integer(server):
    haul_setup(server)
    d = ok(haul(server))
    sp = d["sales"]["Tritanium"]["sell_price"]
    assert sp == 11990
    assert isinstance(sp, int), "sell_price serialized as %r" % (sp,)


def test_trade_competition_counts_are_floats(server):
    trade_setup(server)
    d = ok(trade(server))
    t = d["Tritanium"]
    assert t["buy_competition"] == 2
    assert t["sell_competition"] == 0
    assert isinstance(t["buy_competition"], float), t["buy_competition"]
    assert isinstance(t["sell_competition"], float), t["sell_competition"]
