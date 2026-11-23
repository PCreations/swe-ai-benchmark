"""QA round 2 (checkpoint 3) findings: checkpoint 2 /v1/reprocess regressions.

1. drill_down_base, drill_down_perfect, multiple_items, reproc_base,
   reprocess_with_config, scrap_perfect, gas_eff_base, gas_eff_perfect,
   ice_eff: QA's reference prices these requests, but every price comes back
   null from us. A request that names no market is already priced from any
   loaded order, so the only remaining way to get null with data loaded is
   naming a hub (e.g. "Jita") that has no orders in its station/system. The
   reference does not return null there: it falls back to the other hubs,
   then to every loaded order, the same way as an omitted market.
2. reproc_with_price, scrap_with_config, scrap_drill_with_config: best
   buy/sell match but the *_5pct totals do not. Our 5% values are exact
   multiples of the hub's top order (e.g. 214059640.0) while QA's are
   blended (213838233.64), and QA's sell_5pct is *below* our hub-best-sell
   figure. So the reference's 5% depth uses a wider book than the hub
   (one that has cheaper sells): every loaded (outlier-filtered) order of
   the type. Best buy/sell stay hub prices.
"""
import json

import pytest

from conftest import TRITANIUM, order

AMARR_STATION = 60008494
AMARR_SYSTEM = 30002187
PERIMETER_SYSTEM = 30000144
PERIMETER_STRUCTURE = 1035466617948


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def reprocess(server, payload):
    return server.request("POST", "/v1/reprocess",
                          body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


def perimeter_only_book():
    return [
        order(1, TRITANIUM, 5.0, 1000, False, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
        order(2, TRITANIUM, 4.0, 1000, True, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
    ]


def amarr_only_book():
    return [
        order(1, TRITANIUM, 6.0, 1000, False, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
        order(2, TRITANIUM, 3.0, 1000, True, location_id=AMARR_STATION,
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


@pytest.mark.parametrize("payload", [
    {"items": {"Tritanium": 100}, "market": "Jita"},
    {"items": {"Tritanium": 100}, "market": "jita", "drill_down": True,
     "efficiency": {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}},
])
def test_named_hub_without_orders_falls_back_to_loaded_orders(server, payload):
    assert server.upload_prices(perimeter_only_book())[0] == 200
    status, body = reprocess(server, payload)
    assert status == 201, body
    _assert_priced(body, 400.0, 500.0)


def test_named_hub_without_orders_falls_back_to_hub_with_data(server):
    assert server.upload_prices(amarr_only_book(), market="amarr")[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    _assert_priced(body, 300.0, 600.0)


def test_named_hub_with_nothing_loaded_still_null(server):
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is None, body


def two_hub_book():
    return [
        # Jita 4-4: 50 units each side -> hub best prices 5.0 / 4.0.
        order(1, TRITANIUM, 5.0, 50, False),
        order(2, TRITANIUM, 4.0, 50, True),
        # Amarr station: cheaper sells, lower buys, 1950 units each side.
        order(3, TRITANIUM, 4.5, 1950, False, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
        order(4, TRITANIUM, 3.0, 1950, True, location_id=AMARR_STATION,
              system_id=AMARR_SYSTEM),
    ]


def test_5pct_depth_uses_all_loaded_orders_best_prices_stay_hub(server):
    assert server.upload_prices(two_hub_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    # Pool of 2000 units per side, 5% = 100 units:
    #   sell: 100 @ 4.5             -> 4.5   (Jita only would be 5.0)
    #   buy : 50 @ 4.0 + 50 @ 3.0   -> 3.5   (Jita only would be 4.0)
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
        assert body[section]["sell_5pct"] == approx(450.0), body
        assert body[section]["buy_5pct"] == approx(350.0), body
    assert body["products"]["Tritanium"]["buy"] == approx(400.0), body
    assert body["products"]["Tritanium"]["sell"] == approx(500.0), body


def test_5pct_pooled_depth_with_market_omitted(server):
    # Omitted market defaults to Jita for best prices; depth is still pooled.
    assert server.upload_prices(two_hub_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 1000}})
    assert status == 201, body
    assert body["inputs"]["buy"] == approx(4000.0), body
    assert body["inputs"]["sell"] == approx(5000.0), body
    assert body["inputs"]["sell_5pct"] == approx(4500.0), body
    assert body["inputs"]["buy_5pct"] == approx(3500.0), body
