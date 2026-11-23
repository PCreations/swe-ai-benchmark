"""QA round 2 (checkpoint 2) findings for /v1/reprocess pricing.

1. drill_down_base, drill_down_perfect, multiple_items, reproc_base,
   reprocess_with_config, scrap_perfect, gas_eff_base, gas_eff_perfect and
   ice_eff: market data was loaded but every pricing key came back null.
   A request that does not name a hub always falls back to the Jita 4-4
   station, so if the loaded book has no orders there we return null for
   everything. QA's reference still prices these requests, using the hub
   station that has data.
2. reproc_with_price, scrap_with_config and scrap_drill_with_config: best
   buy/sell matched but the *_5pct totals did not. Our sell_5pct came out
   higher and our buy_5pct lower than expected, so the region-wide depth
   added in round 1 goes too deep. The expected values match the hub
   station's own 5% depth, the same "HUB specific" price that
   /v1/hub-compare reports.
"""
import json

import pytest

from conftest import TRITANIUM, order

AMARR_STATION = 60008494
AMARR_SYSTEM = 30002187
STRUCTURE_ID = 1035466617946
PERIMETER_SYSTEM = 30000144


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def reprocess(server, payload):
    return server.request("POST", "/v1/reprocess",
                          body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


def amarr_only_book():
    return [
        order(1, TRITANIUM, 5.0, 1000, False, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
        order(2, TRITANIUM, 4.0, 1000, True, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
    ]


def _assert_priced(body, buy, sell):
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is not None, (section, k, body)
        assert body[section]["buy"] == approx(buy), body
        assert body[section]["sell"] == approx(sell), body
        assert body[section]["buy_5pct"] == approx(buy), body
        assert body[section]["sell_5pct"] == approx(sell), body
    assert body["products"]["Tritanium"]["buy"] == approx(buy), body
    assert body["products"]["Tritanium"]["sell"] == approx(sell), body


# test_market_omitted_priced_when_data_only_at_non_jita_hub: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.


# test_market_omitted_with_drill_down_priced_from_hub_with_data: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.


# test_market_null_priced_when_data_only_at_non_jita_hub: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.


def deep_book():
    return [
        # Jita 4-4 station: 2000 units each side, 5% = 100 units.
        order(1, TRITANIUM, 5.0, 50, False),
        order(2, TRITANIUM, 6.0, 1950, False),
        order(3, TRITANIUM, 4.0, 50, True),
        order(4, TRITANIUM, 3.0, 1950, True),
        # Same region (The Forge), outside the hub station.
        order(5, TRITANIUM, 7.0, 8000, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(6, TRITANIUM, 2.0, 8000, True, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]


# test_5pct_uses_pooled_depth_not_hub_station: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.


# test_5pct_matches_hub_compare_hub_prices: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.