"""QA round 1 (compress checkpoint): material prices used by /v1/compress.

QA reported `material_value` mismatches in almost every compress scenario.
The ratio between QA's expected value and ours depends only on the material,
not on the quantities or efficiencies. Tritanium is always x1.983 for Jita and
the gas material is always x1.0616, whatever the gas efficiency. So the
per-unit 5% sell price we use is wrong, not the quantities. In "compress jita
only" (spec worked example, 500M Tritanium) QA expects ~4.05 ISK/unit, close
to the spec's ~4.04. We return ~2.04 because compress reads 5% prices from the
hub's whole uploaded market book (a region dump), so cheap sell orders at
other stations pull the price down.

Expected behaviour: material prices in /v1/compress are the hub's prices as
/v1/hub-compare reports them (orders at the hub station). Off-station orders
in the uploaded book do not set the 5% sell/buy price.

Book uploaded as market=jita:
  Jita 4-4   Tritanium sell 4.0 x 1e9, buy 3.9 x 1e9   -> hub prices 4.0 / 3.9
  Perimeter  Tritanium sell 2.0 x 1e9, buy 5.0 x 1e9   (off-station, cheaper sell
             and higher buy; both within outlier cutoffs)
  Jita 4-4   Compressed Veldspar sell 10.0 x 10_000
Compressed Veldspar base: 362.52 Trit/portion -> 1000 Trit needs 3 portions,
yield 1087 Tritanium (excess 87).
"""
import json

import pytest

from conftest import (AMARR_STATION, AMARR_SYSTEM, PERIMETER_STATION,
                      PERIMETER_SYSTEM, order)

TRITANIUM = 34
C_VELDSPAR = 62516
BASE_ONLY = {"base": True, "plus5": False, "plus10": False, "plus15": False}


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=0.011)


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


def _jita_rows(first_id=1):
    off = {"location_id": PERIMETER_STATION, "system_id": PERIMETER_SYSTEM}
    return [
        order(first_id, TRITANIUM, False, 4.0, 1_000_000_000),
        order(first_id + 1, TRITANIUM, True, 3.9, 1_000_000_000),
        order(first_id + 2, TRITANIUM, False, 2.0, 1_000_000_000, **off),
        order(first_id + 3, TRITANIUM, True, 5.0, 1_000_000_000, **off),
        order(first_id + 4, C_VELDSPAR, False, 10.0, 10_000),
    ]


def _amarr_rows(first_id=100):
    at = {"location_id": AMARR_STATION, "system_id": AMARR_SYSTEM}
    off = {"location_id": PERIMETER_STATION, "system_id": PERIMETER_SYSTEM}
    return [
        order(first_id, TRITANIUM, False, 4.0, 1_000_000_000, **at),
        order(first_id + 1, TRITANIUM, True, 3.9, 1_000_000_000, **at),
        order(first_id + 2, TRITANIUM, False, 2.0, 1_000_000_000, **off),
        order(first_id + 3, TRITANIUM, True, 5.0, 1_000_000_000, **off),
        order(first_id + 4, C_VELDSPAR, False, 10.0, 10_000, **at),
    ]


@pytest.fixture
def jita(server):
    r = server.upload_orders(_jita_rows(), market="jita")
    assert r.status == 200, r.body
    return server


def test_hub_compare_reference_price_is_station_price(jita):
    # Anchor: the hub's own reported prices (earlier checkpoint behaviour).
    r = jita.get("/v1/hub-compare/%d" % TRITANIUM)
    assert r.status == 200, r.body
    d = r.json()
    assert d["jita_sell_5pct"] == approx(4.0)
    assert d["jita_buy_5pct"] == approx(3.9)


def test_compress_jita_material_value_uses_hub_sell_5pct(jita):
    d = _compress(jita, ["jita"])
    assert d["buy_list"]["Compressed Veldspar"]["quantity"] == 300
    assert d["yields"]["Tritanium"]["actual"] == 1087
    assert d["material_value"] == approx(1000 * 4.0)


def test_compress_jita_excess_and_yield_values_use_hub_prices(jita):
    d = _compress(jita, ["jita"])
    assert d["excess_value"] == approx(87 * 4.0)
    assert d["yields"]["Tritanium"]["sell"] == approx(1087 * 4.0)
    assert d["yields"]["Tritanium"]["buy"] == approx(1087 * 3.9)


def test_compress_multiple_hubs_material_value_uses_hub_prices(server):
    # Both hubs report the same station prices (sell 4.0), so however the
    # hubs are combined the per-unit sell price must be 4.0.
    r = server.upload_orders(_jita_rows(), market="jita")
    assert r.status == 200, r.body
    r = server.upload_orders(_amarr_rows(), market="amarr")
    assert r.status == 200, r.body
    d = _compress(server, ["Jita", "AMARR"])
    assert d["yields"]["Tritanium"]["actual"] == 1087
    assert d["material_value"] == approx(1000 * 4.0)
    assert d["excess_value"] == approx(87 * 4.0)
