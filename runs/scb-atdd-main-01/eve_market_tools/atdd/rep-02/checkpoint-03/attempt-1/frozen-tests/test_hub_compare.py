"""GET /v1/hub-compare/{typeID}."""

import pytest

SUFFIXES = ["sell", "buy", "sell_volume", "buy_volume", "value", "sell_5pct", "buy_5pct"]
ABSENT_HUBS = ["dodixie", "rens", "hek"]


def test_hub_compare_pyerite(loaded_server):
    status, body = loaded_server.get("/v1/hub-compare/35")
    assert status == 200, body
    assert body["jita_sell"] == pytest.approx(10.0)
    assert body["jita_buy"] == pytest.approx(8.0)
    assert body["jita_sell_volume"] == pytest.approx(200_000_000)
    assert body["jita_buy_volume"] == pytest.approx(125_000_000)
    assert body["jita_sell_5pct"] == pytest.approx(10.0, abs=0.01)
    assert body["jita_buy_5pct"] == pytest.approx(8.0, abs=0.01)
    assert body["jita_value"] == pytest.approx(2.0, abs=0.01)

    assert body["amarr_sell"] == pytest.approx(10.0)
    assert body["amarr_buy"] == pytest.approx(8.0)
    assert body["amarr_sell_volume"] == pytest.approx(123_456_789)
    assert body["amarr_buy_volume"] == pytest.approx(100_000_000)
    assert body["amarr_value"] == pytest.approx(1.23, abs=0.01)


def test_hub_compare_excludes_hubs_without_data(loaded_server):
    status, body = loaded_server.get("/v1/hub-compare/35")
    assert status == 200, body
    for hub in ABSENT_HUBS:
        for s in SUFFIXES:
            assert f"{hub}_{s}" not in body
    for hub in ["jita", "amarr"]:
        for s in SUFFIXES:
            assert f"{hub}_{s}" in body


def test_hub_compare_filters_outliers_and_hub_location(loaded_server):
    status, body = loaded_server.get("/v1/hub-compare/34")
    assert status == 200, body
    # Only orders at the Jita station count; outliers excluded
    assert body["jita_sell"] == pytest.approx(5.0)
    assert body["jita_buy"] == pytest.approx(4.0)
    assert body["jita_sell_volume"] == pytest.approx(1_500_000_000)
    assert body["jita_buy_volume"] == pytest.approx(1_000_000_000)
    assert body["jita_sell_5pct"] == pytest.approx(5.0, abs=0.01)
    assert body["jita_value"] == pytest.approx(7.5, abs=0.01)
    assert body["amarr_sell_volume"] == pytest.approx(1_500_000_000)
    assert body["amarr_buy_volume"] == pytest.approx(1_000_000_000)


def test_hub_compare_item_missing_in_hub_is_null(loaded_server):
    # Isogen has no orders anywhere; Jita and Amarr books exist.
    status, body = loaded_server.get("/v1/hub-compare/37")
    assert status == 200, body
    for hub in ["jita", "amarr"]:
        for s in SUFFIXES:
            assert f"{hub}_{s}" in body
            assert body[f"{hub}_{s}"] is None
    for hub in ABSENT_HUBS:
        assert f"{hub}_sell" not in body


def test_hub_compare_non_hub_orders_ignored(loaded_server):
    # Mexallon is sold only at a Perimeter structure in the 'jita' book.
    status, body = loaded_server.get("/v1/hub-compare/36")
    assert status == 200, body
    assert body["jita_sell"] is None
    assert body["jita_buy"] is None
    assert body["amarr_sell"] == pytest.approx(100.0)


def test_hub_compare_unknown_type_is_404(loaded_server):
    status, body = loaded_server.get("/v1/hub-compare/999999999")
    assert status == 404
    assert body["error"] == "UNKNOWN_ITEMS"
