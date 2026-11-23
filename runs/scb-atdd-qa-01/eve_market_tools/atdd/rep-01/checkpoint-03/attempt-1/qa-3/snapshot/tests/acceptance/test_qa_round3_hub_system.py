"""QA round 3 (checkpoint 2) findings for /v1/reprocess pricing.

Rounds 1 and 2 priced reprocessing from the hub *station* (Jita 4-4 etc.),
optionally falling back to another hub station. QA still reports:

1. drill_down_base, drill_down_perfect, multiple_items, reproc_base,
   reprocess_with_config, scrap_perfect, gas_eff_base, gas_eff_perfect,
   ice_eff: every pricing key null although QA's reference prices them.
   Since we already fall back across all five hub stations, a null result
   means the loaded book had no order *at* any hub station; the reference
   therefore takes "HUB specific" prices from the hub's solar system
   (e.g. every order with system_id = Jita), not just the station.
2. reproc_with_price, scrap_with_config, scrap_drill_with_config: *_5pct
   totals differ. Station-only depth gave values that were too high on both
   sides; region depth (round 1) gave a sell too high and a buy too low.
   An order pool between the two, the hub's solar system, is consistent
   with both observations.
"""
import json

import pytest

from conftest import JITA_STATION, JITA_SYSTEM, PERIMETER_SYSTEM, TRITANIUM, order

AMARR_SYSTEM = 30002187
JITA_STRUCTURE = 1035466617946      # some non-station location in Jita system
AMARR_STRUCTURE = 1035466617947     # some non-station location in Amarr system
PERIMETER_STRUCTURE = 1035466617948


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def reprocess(server, payload):
    return server.request("POST", "/v1/reprocess",
                          body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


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


def jita_system_only_book():
    """No order at Jita 4-4 itself, only elsewhere in the Jita system."""
    return [
        order(1, TRITANIUM, 5.0, 1000, False, location_id=JITA_STRUCTURE,
              system_id=JITA_SYSTEM),
        order(2, TRITANIUM, 4.0, 1000, True, location_id=JITA_STRUCTURE,
              system_id=JITA_SYSTEM),
    ]


def test_market_omitted_priced_from_hub_system_orders(server):
    assert server.upload_prices(jita_system_only_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}})
    assert status == 201, body
    _assert_priced(body, 400.0, 500.0)


def test_market_null_drill_down_priced_from_hub_system_orders(server):
    assert server.upload_prices(jita_system_only_book())[0] == 200
    status, body = reprocess(server, {
        "items": {"Tritanium": 100}, "market": None, "drill_down": True,
        "efficiency": {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}})
    assert status == 201, body
    _assert_priced(body, 400.0, 500.0)


def test_market_jita_priced_from_hub_system_orders(server):
    assert server.upload_prices(jita_system_only_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    _assert_priced(body, 400.0, 500.0)


def test_market_amarr_priced_from_amarr_system_orders(server):
    rows = [
        order(1, TRITANIUM, 6.0, 1000, False, location_id=AMARR_STRUCTURE,
              system_id=AMARR_SYSTEM),
        order(2, TRITANIUM, 3.0, 1000, True, location_id=AMARR_STRUCTURE,
              system_id=AMARR_SYSTEM),
    ]
    assert server.upload_prices(rows, market="amarr")[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Amarr"})
    assert status == 201, body
    _assert_priced(body, 300.0, 600.0)


def test_orders_outside_hub_system_still_price_as_fallback(server):
    # Corrected in QA cp3 round 2: returning null here is what QA kept
    # rejecting; with no hub data the reference falls back to every order.
    rows = [
        order(1, TRITANIUM, 5.0, 1000, False, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
        order(2, TRITANIUM, 4.0, 1000, True, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
    ]
    assert server.upload_prices(rows)[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    _assert_priced(body, 400.0, 500.0)


def layered_book():
    return [
        # Jita 4-4 station: 200 units per side.
        order(1, TRITANIUM, 5.0, 5, False),
        order(2, TRITANIUM, 9.0, 195, False),
        order(3, TRITANIUM, 4.0, 20, True),
        order(4, TRITANIUM, 3.0, 180, True),
        # Elsewhere in the Jita system: 1800 units per side.
        order(5, TRITANIUM, 5.0, 95, False, location_id=JITA_STRUCTURE,
              system_id=JITA_SYSTEM),
        order(6, TRITANIUM, 6.0, 1705, False, location_id=JITA_STRUCTURE,
              system_id=JITA_SYSTEM),
        order(7, TRITANIUM, 3.0, 1800, True, location_id=JITA_STRUCTURE,
              system_id=JITA_SYSTEM),
        # Rest of The Forge (Perimeter): 8000 units per side.
        order(8, TRITANIUM, 6.0, 8000, False, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
        order(9, TRITANIUM, 2.0, 8000, True, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
    ]


def test_5pct_depth_uses_all_loaded_orders(server):
    assert server.upload_prices(layered_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    # Best prices are the same whichever pool is used.
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
    # Corrected in QA cp3 round 2: pooled over every loaded order,
    # 10000 units per side, 5% = 500 units.
    #   sell: 100 @ 5.0 + 400 @ 6.0     -> 5.8  (hub system only: 5.0)
    #   buy : 20 @ 4.0 + 480 @ 3.0      -> 3.04 (hub system only: 3.2)
    for section in ("inputs", "outputs"):
        assert body[section]["sell_5pct"] == approx(580.0), body
        assert body[section]["buy_5pct"] == approx(304.0), body
