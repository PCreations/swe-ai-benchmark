"""QA round 3 (checkpoint 3) findings: checkpoint 2 /v1/reprocess regressions.

1. drill_down_base, drill_down_perfect, multiple_items, reproc_base,
   reprocess_with_config, scrap_perfect, gas_eff_base, gas_eff_perfect,
   ice_eff: *every* pricing key is null (e.g. inputs.buy None, expected
   6759000.0). Our reprocess only returns null for all keys when no order at
   all is loaded (any loaded order gives at least 0.0 totals), so the price
   upload of these scenarios never reached our book, while the reference
   accepted it. The upload that QA's harness performs that we cannot read is
   a streamed body: HTTP/1.1 `Transfer-Encoding: chunked` without a
   Content-Length. We only read Content-Length and treat the body as empty
   (400), so nothing gets loaded.
2. reproc_with_price, scrap_with_config, scrap_drill_with_config: our
   buy_5pct is exactly the best buy x quantity (e.g. 1000000000.0) while the
   reference's is lower and blended (990574626.87): its 5% depth is taken
   over a larger volume pool. The only orders we drop from the pool are
   outliers (buy < 10% of best buy / sell > 10x best sell); real books have
   large low-ball buy orders, which the reference counts in the total volume
   for the 5% slice of reprocess pricing. Best buy/sell are unaffected.
"""
import http.client
import json
import urllib.parse

import pytest

from conftest import REQUEST_TIMEOUT, TRITANIUM, order, prices_gz


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def reprocess(server, payload):
    return server.request("POST", "/v1/reprocess",
                          body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


def chunked_post(server, path, body, chunk_size=64):
    parts = urllib.parse.urlsplit(server.base)
    conn = http.client.HTTPConnection(parts.hostname, parts.port,
                                      timeout=REQUEST_TIMEOUT)
    try:
        chunks = (body[i:i + chunk_size] for i in range(0, len(body), chunk_size))
        conn.request("POST", path, body=chunks,
                     headers={"Content-Type": "application/octet-stream",
                              "Connection": "close"},
                     encode_chunked=True)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            data = raw
        return resp.status, data
    finally:
        conn.close()


def simple_book():
    return [order(1, TRITANIUM, 5.0, 1000, False),
            order(2, TRITANIUM, 4.0, 1000, True)]


def test_chunked_price_upload_is_accepted(server):
    status, body = chunked_post(server, "/v1/prices", prices_gz(simple_book()))
    assert status == 200, body
    assert body == {"status": "PRICES_UPDATED", "count": 2}


@pytest.mark.parametrize("payload", [
    {"items": {"Tritanium": 100}},
    {"items": {"Tritanium": 100}, "drill_down": True,
     "efficiency": {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}},
])
def test_reprocess_priced_after_chunked_upload(server, payload):
    status, body = chunked_post(server, "/v1/prices", prices_gz(simple_book()))
    assert status == 200, body
    status, body = reprocess(server, payload)
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
        assert body[section]["buy_5pct"] == approx(400.0), body
        assert body[section]["sell_5pct"] == approx(500.0), body


def test_chunked_upload_then_regular_request_on_server(server):
    # The server must stay usable after a streamed upload.
    status, _ = chunked_post(server, "/v1/prices", prices_gz(simple_book()))
    assert status == 200
    status, body = server.get(f"/v1/hub-compare/{TRITANIUM}")
    assert status == 200, body
    assert body["jita_sell"] == approx(5.0)


def lowball_book():
    return [
        # Real orders at the Jita hub.
        order(1, TRITANIUM, 5.0, 100, False),
        order(2, TRITANIUM, 4.0, 100, True),
        # Low-ball buy (< 10% of best buy) and high-ball sell (> 10x best
        # sell): outliers for market stats, but part of the volume pool for
        # reprocess 5% depth.
        order(3, TRITANIUM, 0.1, 3900, True),
        order(4, TRITANIUM, 100.0, 3900, False),
    ]


def test_reprocess_5pct_depth_counts_outlier_volume(server):
    assert server.upload_prices(lowball_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    # Best prices ignore outliers.
    assert body["inputs"]["buy"] == approx(400.0), body
    assert body["inputs"]["sell"] == approx(500.0), body
    # 4000 units per side, 5% = 200 units:
    #   buy : 100 @ 4.0 + 100 @ 0.1   -> 2.05  (filtered pool would give 4.0)
    #   sell: 100 @ 5.0 + 100 @ 100.0 -> 52.5  (filtered pool would give 5.0)
    for section in ("inputs", "outputs"):
        assert body[section]["buy_5pct"] == approx(205.0), body
        assert body[section]["sell_5pct"] == approx(5250.0), body


def test_reprocess_5pct_buy_below_best_with_lowball_orders(server):
    # Mirrors QA's observation: expected buy_5pct strictly below best buy.
    assert server.upload_prices(lowball_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 1000}})
    assert status == 201, body
    assert body["inputs"]["buy"] == approx(4000.0), body
    assert body["inputs"]["buy_5pct"] < body["inputs"]["buy"], body
