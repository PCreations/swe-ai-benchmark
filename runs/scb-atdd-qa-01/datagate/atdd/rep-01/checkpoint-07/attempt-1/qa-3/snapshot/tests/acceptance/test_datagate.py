"""Acceptance tests for datagate checkpoint 1: /convert and /datasets/<id>."""

import urllib.parse

import pytest

from conftest import convert, free_port, http_get


def assert_error(resp, status):
    assert resp.status == status, resp.raw
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def ingest(datagate, source, **kw):
    resp = convert(datagate.base, source, **kw)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    endpoint = body["endpoint"]
    assert isinstance(endpoint, str) and endpoint.startswith("/datasets/")
    assert len(endpoint) > len("/datasets/")
    return endpoint


def fetch(datagate, endpoint):
    resp = http_get(datagate.base + endpoint)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    return body


# --------------------------------------------------------------------------
# Successful ingestion and querying
# --------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["comma.csv", "semicolon.csv", "tab.csv"])
def test_delimiter_inference(datagate, source_base, name):
    body = fetch(datagate, ingest(datagate, f"{source_base}/{name}"))
    assert body["columns"] == ["name", "age", "city"]
    assert body["rows"] == [["Alice", 30, "Paris"], ["Bob", 25, "Lyon"]]


def test_columns_and_rows_follow_source_order(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/order.csv"))
    assert body["columns"] == ["zeta", "alpha", "mid"]
    assert body["rows"] == [
        ["z1", "a1", "m1"],
        ["z2", "a2", "m2"],
        ["z3", "a3", "m3"],
    ]


def test_type_inference(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/types.csv"))
    assert body["columns"] == ["label", "count", "price", "neg", "start"]
    rows = body["rows"]
    assert rows == [
        ["apple", 42, 3.5, -7, "08:30"],
        ["pear", 0, 10.25, -1, "9:15"],
        ["plum", 1000, 0.5, -100, "12:00"],
    ]
    for row in rows:
        assert isinstance(row[0], str)
        assert is_number(row[1]) and is_number(row[2]) and is_number(row[3])
        assert isinstance(row[4], str)


def test_quoted_fields(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/quoted.csv"))
    assert body["columns"] == ["name", "note"]
    assert body["rows"] == [["Smith, John", 'said "hi"'], ["Jane", "plain"]]


def test_query_ms_present_and_non_negative(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/comma.csv"))
    assert "query_ms" in body
    assert is_number(body["query_ms"])
    assert body["query_ms"] >= 0


def test_row_limit_default_100(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/rows150.csv"))
    assert body["columns"] == ["id", "label"]
    assert len(body["rows"]) == 100
    assert body["rows"] == [[i, f"row{i}"] for i in range(1, 101)]


def test_exactly_100_rows_all_returned(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/rows100.csv"))
    assert body["rows"] == [[i, f"row{i}"] for i in range(1, 101)]


def test_fewer_rows_than_limit_all_returned(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/rows3.csv"))
    assert body["rows"] == [[1, "row1"], [2, "row2"], [3, "row3"]]


def test_repeated_query_is_stable(datagate, source_base):
    endpoint = ingest(datagate, f"{source_base}/order.csv")
    a = fetch(datagate, endpoint)
    b = fetch(datagate, endpoint)
    assert a["columns"] == b["columns"]
    assert a["rows"] == b["rows"]


# --------------------------------------------------------------------------
# Dataset id determinism
# --------------------------------------------------------------------------

def test_same_source_same_endpoint(datagate, source_base):
    src = f"{source_base}/same.csv"
    first = ingest(datagate, src)
    second = ingest(datagate, src)
    assert first == second
    assert fetch(datagate, second)["rows"] == [[1, 2]]


def test_different_sources_different_endpoints(datagate, source_base):
    a = ingest(datagate, f"{source_base}/same.csv")
    b = ingest(datagate, f"{source_base}/other.csv")
    assert a != b
    assert fetch(datagate, a)["rows"] == [[1, 2]]
    assert fetch(datagate, b)["rows"] == [[3, 4]]


def test_same_source_same_endpoint_across_restarts(start_datagate, source_base):
    src = f"{source_base}/restart.csv"
    first = start_datagate()
    ep1 = ingest(first, src)
    first.stop()
    second = start_datagate()
    ep2 = ingest(second, src)
    assert ep1 == ep2
    assert fetch(second, ep2)["rows"] == [[5, 6]]


# --------------------------------------------------------------------------
# Character encodings
# --------------------------------------------------------------------------

def test_utf8_detected_without_charset(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/utf8.csv"))
    assert body["columns"] == ["nom", "ville"]
    assert body["rows"] == [
        ["René", "Besançon"],
        ["Zoë", "Orléans"],
        ["Jürgen", "Köln"],
    ]


def test_utf8_bom_not_part_of_first_column(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/utf8bom.csv"))
    assert body["columns"] == ["id", "ville"]
    assert body["rows"] == [[1, "Besançon"], [2, "Orléans"]]


def test_explicit_latin1_charset(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/latin1.csv",
                                  charset="latin-1"))
    assert body["columns"] == ["nom", "ville"]
    assert body["rows"] == [["René", "Besançon"], ["Zoë", "Orléans"]]


@pytest.mark.parametrize("charset", ["definitely-not-a-charset", "utf 8 !!", "??"])
def test_unsupported_or_malformed_charset(datagate, source_base, charset):
    assert_error(convert(datagate.base, f"{source_base}/comma.csv",
                         charset=charset), 400)


# --------------------------------------------------------------------------
# /convert errors
# --------------------------------------------------------------------------

def test_missing_source(datagate):
    assert_error(convert(datagate.base), 400)


@pytest.mark.parametrize("bad", ["not-a-url", "http://", "://missing-scheme"])
def test_invalid_url(datagate, bad):
    assert_error(convert(datagate.base, bad), 400)


def test_remote_404(datagate, source_base):
    assert_error(convert(datagate.base, f"{source_base}/does-not-exist.csv"), 404)


def test_remote_500(datagate, source_base):
    assert_error(convert(datagate.base, f"{source_base}/error500"), 404)


def test_unreachable_source(datagate):
    port = free_port()  # closed port, nothing listening
    assert_error(convert(datagate.base, f"http://127.0.0.1:{port}/data.csv"), 404)


@pytest.mark.parametrize("name", ["header_only.csv", "empty.csv", "binary.bin"])
def test_non_tabular_content(datagate, source_base, name):
    assert_error(convert(datagate.base, f"{source_base}/{name}"), 400)


# --------------------------------------------------------------------------
# Routing / envelope / CORS
# --------------------------------------------------------------------------

def test_unknown_dataset_id(datagate):
    assert_error(http_get(f"{datagate.base}/datasets/unknown-id-123"), 404)


@pytest.mark.parametrize("path", ["/", "/nope", "/datasets", "/convert/extra"])
def test_unknown_route(datagate, path):
    assert_error(http_get(datagate.base + path), 404)


def test_responses_are_json(datagate, source_base):
    resp = convert(datagate.base, f"{source_base}/comma.csv")
    assert "json" in resp.headers.get("Content-Type", "").lower()
    resp = http_get(f"{datagate.base}/nope")
    assert "json" in resp.headers.get("Content-Type", "").lower()


def test_cors_headers_on_convert_and_dataset(datagate, source_base):
    origin = "http://example.test"
    hdrs = {"Origin": origin}
    qs = urllib.parse.urlencode({"source": f"{source_base}/cors.csv"})
    r1 = http_get(f"{datagate.base}/convert?{qs}", headers=hdrs)
    assert r1.status == 200
    assert r1.headers.get("Access-Control-Allow-Origin") in ("*", origin)
    r2 = http_get(datagate.base + r1.json()["endpoint"], headers=hdrs)
    assert r2.status == 200
    assert r2.headers.get("Access-Control-Allow-Origin") in ("*", origin)


def test_cors_headers_on_error(datagate):
    origin = "http://example.test"
    r = http_get(f"{datagate.base}/datasets/unknown-id-123",
                 headers={"Origin": origin})
    assert r.status == 404
    assert r.headers.get("Access-Control-Allow-Origin") in ("*", origin)
