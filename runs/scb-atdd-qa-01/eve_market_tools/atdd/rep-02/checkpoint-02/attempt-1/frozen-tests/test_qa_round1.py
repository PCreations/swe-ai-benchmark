"""QA round 1 regressions.

QA observed (a) `total_value` reported in raw ISK instead of billions and
(b) region / type statistics that kept slightly too many orders.  The outlier
cutoffs ("10% of the highest buy price or 10x the lowest sell") are computed
per type over all of that type's orders in the region, not only over the
orders sitting at the hub station; prices (buy/sell/split) are still taken
from the regional hub.
"""
import pytest

from conftest import FORGE, PERIMETER_STATION, PERIMETER_SYSTEM, order

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
PERIMETER_NAME = "Perimeter VI - Ytiri Storage"
PLACID = 10000048
PLACID_SYSTEM = 30003836
PLACID_HUB = 60001390      # Vlillirier V - Moon 2 - Wiyrkomi Corporation Factory
PLACID_OTHER = 60001393    # Vlillirier IV - Moon 13 - Wiyrkomi Corporation Warehouse
VARGUR = 28665
V = 100_000_000


def _perim(oid, type_id, is_buy, price, vol):
    return order(oid, type_id, is_buy, price, vol,
                 location_id=PERIMETER_STATION, system_id=PERIMETER_SYSTEM)


# Jita is the hub (3 sell orders vs 1).  Region-wide for Tritanium:
#   lowest sell = 5 (Perimeter)  -> sell cutoff 50  -> Jita sell @60 is an outlier
#   highest buy = 40 (Perimeter) -> buy cutoff 4    -> Jita buy @3 is an outlier
ROWS = [
    order(1, 34, False, 10.0, V),
    order(2, 34, False, 12.0, V),
    order(3, 34, False, 60.0, V),
    order(4, 34, True, 10.0, V),
    order(5, 34, True, 3.0, V),
    _perim(6, 34, False, 5.0, V),
    _perim(7, 34, True, 40.0, V),
]


@pytest.fixture
def forge(server):
    r = server.upload_orders(ROWS)
    assert r.status == 200, r.body
    return server


def test_region_stats_use_region_wide_outlier_cutoffs(forge):
    r = forge.get("/v1/market/%d" % FORGE)
    assert r.status == 200, r.body
    d = r.json()
    assert d["name"] == "The Forge"
    assert d["sell_orders"] == 3
    assert d["buy_orders"] == 2
    assert d["sell_value"] == pytest.approx(2.7, abs=1e-9)
    assert d["buy_value"] == pytest.approx(5.0, abs=1e-9)
    assert d["unique_items"] == 1


def test_region_stats_types_use_region_wide_cutoffs(forge):
    r = forge.get("/v1/market/%d" % FORGE, params={"type_ids": "34"})
    assert r.status == 200, r.body
    d = r.json()
    assert d["sell_orders"] == 3
    assert d["buy_orders"] == 2
    trit = d["types"]["Tritanium"]
    assert trit["sell_orders"] == 3
    assert trit["buy_orders"] == 2
    assert trit["buy"] == pytest.approx(10.0)
    assert trit["sell"] == pytest.approx(10.0)
    assert trit["split"] == pytest.approx(10.0)


def test_region_hubs_use_region_wide_cutoffs(forge):
    r = forge.get("/v1/market/%d" % FORGE, params={"hubs": "2"})
    assert r.status == 200, r.body
    d = r.json()
    assert d["sell_orders"] == 3
    hubs = d["hubs"]
    assert [h["station"] for h in hubs] == [JITA_NAME, PERIMETER_NAME]
    assert hubs[0]["orders"] == 2
    assert hubs[0]["sell_value"] == pytest.approx(2.2, abs=1e-9)
    assert hubs[1]["orders"] == 1
    assert hubs[1]["sell_value"] == pytest.approx(0.5, abs=1e-9)


def test_type_detail_tritanium_region_wide_cutoffs(forge):
    r = forge.get("/v1/market/%d/34" % FORGE)
    assert r.status == 200, r.body
    d = r.json()
    assert d["name"] == "Tritanium"
    assert d["sell_threshold"] == pytest.approx(50.0)
    assert d["buy_threshold"] == pytest.approx(4.0)
    assert d["sell_orders"] == 3
    assert d["buy_orders"] == 2
    assert d["sell_volume"] == 3 * V
    assert d["buy_volume"] == 2 * V


def test_placid_region_stats(server):
    hub = lambda oid, t, b, p: order(oid, t, b, p, 1000, location_id=PLACID_HUB,
                                     system_id=PLACID_SYSTEM)
    other = lambda oid, t, b, p: order(oid, t, b, p, 1000, location_id=PLACID_OTHER,
                                       system_id=PLACID_SYSTEM)
    rows = [
        hub(1, 35, False, 100.0),
        hub(2, 35, False, 900.0),     # > 10x region-wide lowest sell (80)
        hub(3, 35, True, 90.0),
        other(4, 35, False, 80.0),
        other(5, 35, True, 1000.0),   # region-wide highest buy -> cutoff 100
    ]
    assert server.upload_orders(rows).status == 200
    r = server.get("/v1/market/%d" % PLACID)
    assert r.status == 200, r.body
    d = r.json()
    assert d["name"] == "Placid"
    assert d["sell_orders"] == 2
    assert d["buy_orders"] == 1


def test_type_detail_total_value_in_billions(server):
    rows = [
        order(1, VARGUR, False, 1_000_000_000.0, 10),
        order(2, VARGUR, False, 1_200_000_000.0, 10),
        order(3, VARGUR, True, 900_000_000.0, 5),
    ]
    assert server.upload_orders(rows).status == 200
    r = server.get("/v1/market/%d/%d" % (FORGE, VARGUR))
    assert r.status == 200, r.body
    d = r.json()
    assert d["name"] == "Vargur"
    # 5% of 20 units = 1 unit @ 1.0B; 1.0B * 20 units = 20 B
    assert d["sell_5pct"] == pytest.approx(1_000_000_000.0)
    assert d["sell_volume"] == 20
    assert d["total_value"] == pytest.approx(20.0, abs=1e-9)
