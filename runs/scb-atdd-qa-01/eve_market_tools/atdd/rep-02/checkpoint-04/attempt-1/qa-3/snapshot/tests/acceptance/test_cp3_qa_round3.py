"""QA round 3 (compress checkpoint): multi-hub material prices.

QA reports `material_value` / `excess_value` mismatches in every multi-hub
compress scenario (all five hubs, all hubs pyerite, amarr hek, dodixie rens,
efficiency with shipping, low cost weight, mixed category, multi material).
The single-hub "jita only" scenario passes, so the per-hub 5% price is right.
Only the way the selected hubs are combined is wrong.

  * round 2: pooling the hubs' orders into one 5% average -> ours 4-22% BELOW
  * round 3: highest per-hub 5% price                  -> ours 3.5-30% ABOVE
    (e.g. Pyerite, all hubs: ours 13.405 ISK/unit, QA 12.907)

QA's price is between the pooled price and the highest hub price: the
average of the selected hubs' own 5% prices. In the book below each hub has
the same volume, so the simple mean and a volume-weighted mean of the hub
prices agree. Every other way of combining the hubs gives a different value:

  Tritanium   Jita 4-4: sell 4.0 x100, buy 3.0 x100
              Amarr:    sell 6.0 x100, buy 2.0 x100
  sell 5%: mean 5.0 | max 6.0 | min 4.0 | pooled (5% of 200 -> Jita) 4.0
  buy  5%: mean 2.5 | max 3.0 | min 2.0 | pooled 3.0
Compressed Veldspar is sold only at Jita (10 ISK): 1000 Tritanium -> 3
portions -> 1087 Tritanium (excess 87).
"""
import json

import pytest

from conftest import AMARR_STATION, AMARR_SYSTEM, order

TRITANIUM = 34
C_VELDSPAR = 62516
BASE_ONLY = {"base": True, "plus5": False, "plus10": False, "plus15": False}
AT_AMARR = {"location_id": AMARR_STATION, "system_id": AMARR_SYSTEM}


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=0.011)


@pytest.fixture
def two_hubs(server):
    jita = [
        order(1, TRITANIUM, False, 4.0, 100),
        order(2, TRITANIUM, True, 3.0, 100),
        order(3, C_VELDSPAR, False, 10.0, 10_000),
    ]
    amarr = [
        order(101, TRITANIUM, False, 6.0, 100, **AT_AMARR),
        order(102, TRITANIUM, True, 2.0, 100, **AT_AMARR),
    ]
    assert server.upload_orders(jita, market="jita").status == 200
    assert server.upload_orders(amarr, market="amarr").status == 200
    return server


def _compress(client, hubs):
    payload = {
        "materials": {"Tritanium": 1000},
        "hubs": hubs,
        "cost_per_m3": 350.0,
        "collateral_tax": 0.0,
        "efficiencies": {"ore": 0.9063, "gas": 0.95},
        "ore_variants": BASE_ONLY,
    }
    r = client.request("POST", "/v1/compress", data=json.dumps(payload).encode("utf-8"),
                       headers={"Content-Type": "application/json"})
    assert r.status == 200, r.body
    return r.json()


def test_anchor_each_hub_reports_its_own_prices(two_hubs):
    d = two_hubs.get("/v1/hub-compare/%d" % TRITANIUM).json()
    assert d["jita_sell_5pct"] == approx(4.0)
    assert d["amarr_sell_5pct"] == approx(6.0)
    assert d["jita_buy_5pct"] == approx(3.0)
    assert d["amarr_buy_5pct"] == approx(2.0)


@pytest.mark.parametrize("hubs", [["jita", "amarr"], ["AMARR", "Jita"]])
def test_material_value_uses_mean_of_hub_prices(two_hubs, hubs):
    d = _compress(two_hubs, hubs)
    assert d["buy_list"]["Compressed Veldspar"]["quantity"] == 300
    assert d["yields"]["Tritanium"]["actual"] == 1087
    assert d["material_value"] == approx(1000 * 5.0)


def test_excess_value_uses_mean_of_hub_prices(two_hubs):
    d = _compress(two_hubs, ["jita", "amarr"])
    assert d["excess_value"] == approx(87 * 5.0)


def test_yield_values_use_mean_of_hub_prices(two_hubs):
    d = _compress(two_hubs, ["jita", "amarr"])
    assert d["yields"]["Tritanium"]["sell"] == approx(1087 * 5.0)
    assert d["yields"]["Tritanium"]["buy"] == approx(1087 * 2.5)


def test_raw_ship_collateral_uses_mean_material_value(two_hubs):
    payload = {
        "materials": {"Tritanium": 1000},
        "hubs": ["jita", "amarr"],
        "cost_per_m3": 350.0,
        "collateral_tax": 0.05,
        "efficiencies": {"ore": 0.9063, "gas": 0.95},
        "ore_variants": BASE_ONLY,
    }
    r = two_hubs.request("POST", "/v1/compress", data=json.dumps(payload).encode("utf-8"),
                         headers={"Content-Type": "application/json"})
    assert r.status == 200, r.body
    d = r.json()
    assert d["material_value"] == approx(5000.0)
    # 1000 Trit * 0.01 m3 * 350 + 5000 ISK * 5%
    assert d["raw_ship"] == approx(3500.0 + 250.0)
