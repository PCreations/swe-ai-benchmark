"""Behaviour of a server that has no price data loaded."""


def test_hub_compare_without_any_data_is_404(fresh_server):
    status, body = fresh_server.get("/v1/hub-compare/34")
    assert status == 404
    assert body["error"] == "NO_PRICE_DATA"
    assert isinstance(body["details"], str) and body["details"]
