"""GET /v1/hub-compare/{typeID}."""
import pytest

from conftest import AMARR_STATION, AMARR_SYSTEM, order

SUFFIXES = ["sell", "buy", "sell_volume", "buy_volume", "value",
            "sell_5pct", "buy_5pct"]

JITA_ROWS = [
    order(1, 34, False, 5_000_000.0, 40),
    order(2, 34, False, 6_000_000.0, 360),
    order(3, 34, False, 7_000_000.0, 600),
    order(4, 34, False, 100_000_000.0, 10),   # outlier
    order(5, 34, True, 4_000_000.0, 10),
    order(6, 34, True, 3_000_000.0, 190),
    order(7, 34, True, 2_000_000.0, 200),
    order(8, 34, True, 300_000.0, 50),        # outlier
]

AMARR_ROWS = [
    order(101, 35, False, 12.0, 1000, location_id=AMARR_STATION,
          system_id=AMARR_SYSTEM),
    order(102, 35, True, 10.0, 1000, location_id=AMARR_STATION,
          system_id=AMARR_SYSTEM),
]


@pytest.fixture
def hubs_server(server):
    assert server.upload_orders(JITA_ROWS, market="jita").status == 200
    assert server.upload_orders(AMARR_ROWS, market="amarr").status == 200
    return server


def test_hub_compare_values_for_present_hub(hubs_server):
    r = hubs_server.get("/v1/hub-compare/34")
    assert r.status == 200, r.body
    d = r.json()
    assert d["jita_sell"] == pytest.approx(5_000_000.0)
    assert d["jita_buy"] == pytest.approx(4_000_000.0)
    assert d["jita_sell_volume"] == pytest.approx(1000)
    assert d["jita_buy_volume"] == pytest.approx(400)
    assert d["jita_sell_5pct"] == pytest.approx(5_200_000.0)
    assert d["jita_buy_5pct"] == pytest.approx(3_500_000.0)
    assert d["jita_value"] == pytest.approx(5.2)


def test_hub_compare_item_missing_in_hub_is_null(hubs_server):
    d = hubs_server.get("/v1/hub-compare/34").json()
    for s in SUFFIXES:
        assert ("amarr_" + s) in d
        assert d["amarr_" + s] is None


def test_hub_compare_excludes_hubs_without_data(hubs_server):
    d = hubs_server.get("/v1/hub-compare/34").json()
    for hub in ("dodixie", "rens", "hek"):
        for s in SUFFIXES:
            assert (hub + "_" + s) not in d
    expected = {h + "_" + s for h in ("jita", "amarr") for s in SUFFIXES}
    assert set(d.keys()) == expected


def test_hub_compare_other_hub_values(hubs_server):
    d = hubs_server.get("/v1/hub-compare/35").json()
    assert d["amarr_sell"] == pytest.approx(12.0)
    assert d["amarr_buy"] == pytest.approx(10.0)
    assert d["amarr_sell_volume"] == pytest.approx(1000)
    assert d["amarr_buy_volume"] == pytest.approx(1000)
    assert d["amarr_sell_5pct"] == pytest.approx(12.0)
    assert d["amarr_buy_5pct"] == pytest.approx(10.0)
    for s in SUFFIXES:
        assert d["jita_" + s] is None


def test_hub_compare_no_data_is_404(server):
    r = server.get("/v1/hub-compare/34")
    assert r.status == 404
    body = r.json()
    assert body["error"] == "NO_PRICE_DATA"
    assert "details" in body
