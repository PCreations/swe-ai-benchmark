"""Acceptance tests for POST /v1/volumes and POST /v1/profit/reprocess.

SDE facts used:
  Survey Scanner I (scrap, portion 1) -> Tritanium 1111
  'Basic' Reinforced Bulkheads (scrap, portion 1) -> Pyerite 625
  Silver Sculpture (scrap, portion 1) -> Pyerite 5000
"""

import pytest

from conftest import FORGE, JITA_STATION, JITA_SYSTEM, PYERITE, TRITANIUM, Server, order, prices_gz
from profit_helpers import DAYS, history_rows, post_json, volumes_gz

SCANNER = 444
BULKHEADS = 1240
SCULPTURE = 17759
SCANNER_NAME = "Survey Scanner I"
BULKHEADS_NAME = "'Basic' Reinforced Bulkheads"
SCULPTURE_NAME = "Silver Sculpture"

APPROX = dict(rel=1e-6, abs=1e-6)


# ------------------------------------------------------------------ volumes


def test_volumes_upload_counts_rows(make_server):
    s = make_server()
    rows = history_rows(FORGE, TRITANIUM, 5.0, 1000) + history_rows(
        FORGE, PYERITE, 10.0, 500, days=DAYS[:7]
    )
    r = s.post_bytes("/v1/volumes", volumes_gz(rows))
    assert r.status == 200, r.body
    assert r.json() == {"status": "VOLUME_UPDATED", "count": 37}


def test_volumes_upload_example_rows(make_server):
    s = make_server()
    rows = [
        ["2025-11-01", 10000002, 20, 704.9, 749.8, 704.9, 144, 1413797],
        ["2025-11-02", 10000002, 20, 759.5, 759.6, 757.0, 132, 2874900],
        ["2025-11-03", 10000002, 20, 700.9, 749.3, 700.2, 135, 1270106],
        ["2025-11-04", 10000002, 20, 749.3, 762.0, 702.0, 146, 1905636],
        ["2025-11-05", 10000002, 20, 772.4, 772.4, 772.3, 129, 1274267],
    ]
    r = s.post_bytes("/v1/volumes", volumes_gz(rows))
    assert r.status == 200, r.body
    assert r.json() == {"status": "VOLUME_UPDATED", "count": 5}


# --------------------------------------------------------- profit/reprocess


@pytest.fixture(scope="module")
def rp_srv():
    s = Server().start()
    try:
        J = (JITA_STATION, JITA_SYSTEM)
        orders = [
            # Tritanium buy orders: 12 scanners worth at 10, then 1 ISK.
            order(1, TRITANIUM, 10.0, 1111 * 12, True, *J),
            order(2, TRITANIUM, 1.0, 10_000_000, True, *J),
            # Pyerite buy orders
            order(3, PYERITE, 100.0, 1_000_000, True, *J),
            # Survey Scanner I sell orders
            order(10, SCANNER, 5000.0, 10, False, *J),
            order(11, SCANNER, 8000.0, 5, False, *J),
            order(12, SCANNER, 12000.0, 5, False, *J),
            # Bulkheads sell orders
            order(20, BULKHEADS, 30000.0, 2, False, *J),
            # Unprofitable: Sculpture worth 500,000 in Pyerite
            order(30, SCULPTURE, 600000.0, 10, False, *J),
        ]
        r = s.post_bytes("/v1/prices?market=jita", prices_gz(orders))
        assert r.status == 200, r.body
        yield s
    finally:
        s.stop()


def rp(server, **kw):
    payload = {"k": 10, "hub": "jita", "sort_by": "profit", "sales_tax": 0.0,
               "scrap_efficiency": 1.0}
    payload.update(kw)
    r = post_json(server, "/v1/profit/reprocess", payload)
    assert r.status == 200, r.body
    return r.json()


def by_name(body):
    return {it["item"]: it for it in body["items"]}


def test_reprocess_respects_order_volumes(rp_srv):
    body = rp(rp_srv)
    items = by_name(body)
    sc = items[SCANNER_NAME]
    assert sc["quantity"] == 12
    assert sc["cost"] == pytest.approx(10 * 5000 + 2 * 8000, **APPROX)
    assert sc["value"] == pytest.approx(12 * 1111 * 10.0, **APPROX)
    assert sc["profit"] == pytest.approx(133320 - 66000, **APPROX)
    assert sc["max_price"] == pytest.approx(8000.0, **APPROX)
    ratio = sc["profit"] / sc["cost"]
    assert sc["roi"] == pytest.approx(ratio, rel=1e-3) or sc["roi"] == pytest.approx(
        100 * ratio, rel=1e-3
    )


def test_reprocess_second_item_and_totals(rp_srv):
    body = rp(rp_srv)
    items = by_name(body)
    bh = items[BULKHEADS_NAME]
    assert bh["quantity"] == 2
    assert bh["cost"] == pytest.approx(60000.0, **APPROX)
    assert bh["value"] == pytest.approx(2 * 625 * 100.0, **APPROX)
    assert bh["profit"] == pytest.approx(65000.0, **APPROX)
    assert bh["max_price"] == pytest.approx(30000.0, **APPROX)
    assert body["cost"] == pytest.approx(66000 + 60000, **APPROX)
    assert body["revenue"] == pytest.approx(133320 + 125000, **APPROX)
    assert body["profit"] == pytest.approx(67320 + 65000, **APPROX)


def test_reprocess_excludes_unprofitable(rp_srv):
    body = rp(rp_srv)
    names = [it["item"] for it in body["items"]]
    assert SCULPTURE_NAME not in names
    assert set(names) == {SCANNER_NAME, BULKHEADS_NAME}


def test_reprocess_sort_by_profit(rp_srv):
    body = rp(rp_srv, sort_by="profit")
    assert [it["item"] for it in body["items"]] == [SCANNER_NAME, BULKHEADS_NAME]


def test_reprocess_sort_by_roi(rp_srv):
    body = rp(rp_srv, sort_by="roi")
    assert [it["item"] for it in body["items"]] == [BULKHEADS_NAME, SCANNER_NAME]


def test_reprocess_k_limits_items(rp_srv):
    body = rp(rp_srv, k=1, sort_by="roi")
    assert [it["item"] for it in body["items"]] == [BULKHEADS_NAME]
    body = rp(rp_srv, k=1, sort_by="profit")
    assert [it["item"] for it in body["items"]] == [SCANNER_NAME]


def test_reprocess_sales_tax_reduces_profit(rp_srv):
    body = rp(rp_srv, sales_tax=0.04)
    sc = by_name(body)[SCANNER_NAME]
    assert sc["quantity"] == 12
    assert sc["cost"] == pytest.approx(66000.0, **APPROX)
    assert 0 < sc["profit"] < 67320 - 1
    assert body["profit"] < 67320 + 65000 - 1
