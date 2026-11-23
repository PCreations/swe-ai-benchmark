"""QA round 3 (reprocessing checkpoint): hub 5% prices in reprocess totals.

QA still reports `buy_5pct` / `sell_5pct` total mismatches for
reproc_with_price, scrap_with_config and scrap_drill_with_config, while
products, volumes and quantities match.  History of `inputs.sell_5pct` in
reproc_with_price (expected 81701799.2):
  * hub station only, unrounded unit price ........ 81700446.24
  * hub solar system, 2-decimal unit price ........ 81700495.10
Widening the order set moved us towards QA's value, and QA's sell 5% average
is *higher* than ours, i.e. its 5% slice digs deeper into the sell book: QA
counts more volume than the hub system holds.  Hypothesis: "HUB specific
prices" are the prices of the order book uploaded for that hub's market
(`POST /v1/prices?market=jita`) as a whole, not only the orders located in
the hub's solar system.  The 5% averages are therefore computed over every
order of the type in that market's book (outlier filter applied per type over
that same book).

Order book uploaded as market=jita (all kept by the outlier filter):
  Tritanium sell 4.00 x1 @ Jita, 6.00 x39 @ Perimeter -> 5% of 40 = 2 units
      sell_5pct = (4 + 6) / 2 = 5.00   (hub system only would give 4.00)
  Tritanium buy  3.00 x1 @ Jita, 2.00 x39 @ Perimeter
      buy_5pct  = (3 + 2) / 2 = 2.50   (hub system only would give 3.00)
  Pyerite: same layout +10 ISK -> sell_5pct 15.00, buy_5pct 12.50
Best prices stay at the Jita station (sell 4 / buy 3, Pyerite 14 / 13).

CORRECTED in QA round 2 of the compress checkpoint. The whole-book
hypothesis was wrong: QA then reported inputs.sell 56,810,000 against an
expected 81,686,400, because off-hub orders from the region book pulled the
price down. Every price is now the hub station's own price (as in
/v1/hub-compare), so the Perimeter orders do not count:
    Tritanium sell_5pct 4.00 / buy_5pct 3.00, Pyerite 14.00 / 13.00.
"""
import json

import pytest

from conftest import PERIMETER_STATION, PERIMETER_SYSTEM, order

TRITANIUM, PYERITE = 34, 35


def _book(type_id, base, first_id):
    return [
        order(first_id, type_id, False, 4.0 + base, 1),
        order(first_id + 1, type_id, False, 6.0 + base, 39,
              location_id=PERIMETER_STATION, system_id=PERIMETER_SYSTEM),
        order(first_id + 2, type_id, True, 3.0 + base, 1),
        order(first_id + 3, type_id, True, 2.0 + base, 39,
              location_id=PERIMETER_STATION, system_id=PERIMETER_SYSTEM),
    ]


ROWS = _book(TRITANIUM, 0.0, 1) + _book(PYERITE, 10.0, 100)


def post_json(client, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return client.request("POST", path, data=json.dumps(payload).encode("utf-8"),
                          headers=h)


@pytest.fixture
def priced(server):
    r = server.upload_orders(ROWS, market="jita")
    assert r.status == 200, r.body
    return server


def _key(client):
    r = post_json(client, "/v1/config", {"skills": {"Scrapmetal Processing": 5}})
    assert r.status == 201, r.body
    return r.json()["key"]


def test_reproc_with_price_5pct_ignores_off_hub_orders(priced):
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Tritanium": 1_000_000}, "market": "Jita",
    })
    assert r.status == 201, r.body
    d = r.json()
    assert d["inputs"]["sell"] == pytest.approx(4_000_000.0, abs=0.01)
    assert d["inputs"]["buy"] == pytest.approx(3_000_000.0, abs=0.01)
    assert d["inputs"]["sell_5pct"] == pytest.approx(4_000_000.0, abs=0.01)
    assert d["inputs"]["buy_5pct"] == pytest.approx(3_000_000.0, abs=0.01)
    assert d["outputs"]["sell_5pct"] == pytest.approx(4_000_000.0, abs=0.01)
    assert d["outputs"]["buy_5pct"] == pytest.approx(3_000_000.0, abs=0.01)
    assert d["products"]["Tritanium"]["sell"] == pytest.approx(4_000_000.0, abs=0.01)
    assert d["products"]["Tritanium"]["buy"] == pytest.approx(3_000_000.0, abs=0.01)


@pytest.mark.parametrize("drill_down", [False, True],
                         ids=["scrap_with_config", "scrap_drill_with_config"])
def test_scrap_with_config_5pct_ignores_off_hub_orders(priced, drill_down):
    key = _key(priced)
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Radio S": 300_000}, "market": "Jita", "drill_down": drill_down,
    }, headers={"X-API-Key": key})
    assert r.status == 201, r.body
    d = r.json()
    # Radio S: 8 Pyerite per unit at 55% -> 1,320,000 Pyerite
    assert d["products"]["Pyerite"]["quantity"] == 1_320_000
    assert d["outputs"]["sell"] == pytest.approx(1_320_000 * 14.0, abs=0.01)
    assert d["outputs"]["buy"] == pytest.approx(1_320_000 * 13.0, abs=0.01)
    assert d["outputs"]["sell_5pct"] == pytest.approx(1_320_000 * 14.0, abs=0.01)
    assert d["outputs"]["buy_5pct"] == pytest.approx(1_320_000 * 13.0, abs=0.01)
