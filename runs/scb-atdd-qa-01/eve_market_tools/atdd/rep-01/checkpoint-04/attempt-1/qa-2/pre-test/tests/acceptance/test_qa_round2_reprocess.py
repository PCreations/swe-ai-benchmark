"""QA round 1 (checkpoint 2) findings for /v1/reprocess pricing.

* reproc_base / drill_down_* / multiple_items / scrap_perfect / gas_eff_* /
  ice_eff / reprocess_with_config: QA expected numeric prices where we
  returned null for every pricing key while market data was loaded. An
  omitted `market` already defaults to Jita, so these scenarios send
  `"market": null`; the reference still prices them at the Jita hub.
* reproc_with_price / scrap_with_config / scrap_drill_with_config: best
  buy/sell matched but the *_5pct totals did not. Our totals were the hub
  station's top order only; QA's went deeper into the book, i.e. the 5%
  averages are taken over the hub's region (outlier-filtered), while
  buy/sell remain the hub station's best prices.
"""
import json

import pytest

from conftest import TRITANIUM, order

STRUCTURE_ID = 1035466617946
PERIMETER_SYSTEM = 30000144


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def reprocess(server, payload):
    return server.request("POST", "/v1/reprocess",
                          body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


def jita_only_book():
    return [order(1, TRITANIUM, 5.0, 1000, False),
            order(2, TRITANIUM, 4.0, 1000, True)]


# test_market_null_still_priced_with_loaded_data: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.


# test_market_null_with_drill_down_and_efficiency_priced: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.


def region_book():
    return [
        order(1, TRITANIUM, 5.0, 100, False),
        order(2, TRITANIUM, 4.0, 100, True),
        # Same region (The Forge), outside the Jita hub station.
        order(3, TRITANIUM, 6.0, 1900, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(4, TRITANIUM, 3.0, 1900, True, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]


# test_5pct_goes_deeper_than_hub_station_top_order: removed in QA cp4 round 1. It was written from a reversed reading of
# QA's DeepDiff output (old_value is OUR response, new_value the EXPECTED one);
# the corrected expectation lives in test_qa_cp4_round1.py.