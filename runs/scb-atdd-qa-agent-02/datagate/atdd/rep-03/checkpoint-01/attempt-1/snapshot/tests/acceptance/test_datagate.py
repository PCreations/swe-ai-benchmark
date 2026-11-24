import re

import pytest

from conftest import free_port, start_datagate, stop_datagate


def convert_ok(dg, source, **extra):
    params = {"source": source, **extra}
    status, _, data = dg.convert(params)
    assert status == 200, (status, data)
    assert data["ok"] is True
    assert re.fullmatch(r"/datasets/[^/?#]+", data["endpoint"]), data
    return data["endpoint"]


def load(dg, source, **extra):
    endpoint = convert_ok(dg, source, **extra)
    status, _, data = dg.request(endpoint)
    assert status == 200, (status, data)
    assert data["ok"] is True
    return data


def assert_error(status, data, expected):
    assert status == expected, (status, data)
    assert isinstance(data, dict), data
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


# ---------- ingestion + query basics ----------

def test_comma_csv_roundtrip(dg, files_base):
    data = load(dg, files_base + "/comma.csv")
    assert data["columns"] == ["name", "age", "score"]
    assert data["rows"] == [["alice", 30, 1.5], ["bob", 25, 2.75]]


def test_semicolon_delimiter_inferred(dg, files_base):
    data = load(dg, files_base + "/semicolon.csv")
    assert data["columns"] == ["city", "population", "area"]
    assert data["rows"] == [["Paris", 2148000, 105.4], ["Lyon", 513000, 47.87]]


def test_tab_delimiter_inferred(dg, files_base):
    data = load(dg, files_base + "/tab.csv")
    assert data["columns"] == ["id", "label", "value"]
    assert data["rows"] == [[1, "first", 10], [2, "second", 20]]


def test_quoted_fields(dg, files_base):
    data = load(dg, files_base + "/quoted.csv")
    assert data["columns"] == ["name", "comment"]
    assert data["rows"] == [["Smith, John", 'said "hi"'], ["plain", "text"]]


def test_column_and_row_order_preserved(dg, files_base):
    data = load(dg, files_base + "/order.csv")
    assert data["columns"] == ["zeta", "alpha", "mid"]
    assert data["rows"] == [["z1", "a1", "m1"], ["z2", "a2", "m2"], ["z3", "a3", "m3"]]


def test_query_ms_present_and_non_negative(dg, files_base):
    data = load(dg, files_base + "/comma.csv")
    assert "query_ms" in data
    assert isinstance(data["query_ms"], (int, float)) and not isinstance(data["query_ms"], bool)
    assert data["query_ms"] >= 0


# ---------- type handling ----------

def test_type_inference(dg, files_base):
    data = load(dg, files_base + "/types.csv")
    assert data["columns"] == ["label", "count", "ratio", "neg", "start", "alt", "noon"]
    assert data["rows"] == [
        ["alpha", 42, 3.14, -7, "08:30", "9:15", "12:00"],
        ["beta", 0, 0.5, -2.5, "17:45", "7:05", "23:59"],
    ]
    row = data["rows"][0]
    assert type(row[1]) is int
    assert type(row[2]) is float
    assert all(isinstance(v, str) for v in row[4:])


def test_type_inference_deterministic(dg, files_base):
    a = load(dg, files_base + "/types.csv")
    b = load(dg, files_base + "/types.csv")
    assert a["columns"] == b["columns"]
    assert a["rows"] == b["rows"]


# ---------- row limit ----------

def test_rows_limited_to_100(dg, files_base):
    data = load(dg, files_base + "/many.csv")
    assert data["columns"] == ["n", "label"]
    assert len(data["rows"]) == 100
    assert data["rows"] == [[i, f"item{i}"] for i in range(1, 101)]


def test_fewer_than_100_rows_returns_all(dg, files_base):
    data = load(dg, files_base + "/few.csv")
    assert data["rows"] == [[i, f"item{i}"] for i in range(1, 6)]


# ---------- encodings ----------

def test_utf8_detected(dg, files_base):
    data = load(dg, files_base + "/utf8.csv")
    assert data["columns"] == ["name", "city"]
    assert data["rows"] == [["José", "Zürich"], ["Renée", "Köln"]]


def test_utf8_bom_stripped(dg, files_base):
    data = load(dg, files_base + "/utf8bom.csv")
    assert data["columns"] == ["name", "city"]
    assert data["rows"] == [["José", "Zürich"]]


def test_explicit_latin1_charset(dg, files_base):
    data = load(dg, files_base + "/latin1.csv", charset="latin-1")
    assert data["columns"] == ["name", "city"]
    assert data["rows"] == [["José", "Zürich"], ["Renée", "Köln"]]


@pytest.mark.parametrize("charset", ["not-a-real-charset", "utf-99", "@@@"])
def test_unsupported_charset_400(dg, files_base, charset):
    status, _, data = dg.convert({"source": files_base + "/comma.csv", "charset": charset})
    assert_error(status, data, 400)


# ---------- id determinism ----------

def test_same_source_same_endpoint(dg, files_base):
    src = files_base + "/other.csv"
    assert convert_ok(dg, src) == convert_ok(dg, src)


def test_different_sources_different_endpoints(dg, files_base):
    a = convert_ok(dg, files_base + "/comma.csv")
    b = convert_ok(dg, files_base + "/semicolon.csv")
    assert a != b
    da = dg.request(a)[2]
    db = dg.request(b)[2]
    assert da["columns"] == ["name", "age", "score"]
    assert db["columns"] == ["city", "population", "area"]


def test_same_source_same_endpoint_across_restarts(dg, files_base):
    src = files_base + "/few.csv"
    first = convert_ok(dg, src)
    proc, other = start_datagate()
    try:
        second = convert_ok(other, src)
    finally:
        stop_datagate(proc)
    assert first == second


# ---------- ingestion errors ----------

def test_missing_source_400(dg):
    status, _, data = dg.convert({})
    assert_error(status, data, 400)


def test_empty_source_400(dg):
    status, _, data = dg.convert({"source": ""})
    assert_error(status, data, 400)


@pytest.mark.parametrize("bad", ["not a url", "just-text", "http://", "://missing-scheme"])
def test_invalid_url_400(dg, bad):
    status, _, data = dg.convert({"source": bad})
    assert_error(status, data, 400)


def test_unreachable_source_404(dg):
    port = free_port()  # nothing listens here
    status, _, data = dg.convert({"source": f"http://127.0.0.1:{port}/data.csv"})
    assert_error(status, data, 404)


def test_remote_404_returns_404(dg, files_base):
    status, _, data = dg.convert({"source": files_base + "/does-not-exist.csv"})
    assert_error(status, data, 404)


def test_remote_500_returns_404(dg, files_base):
    status, _, data = dg.convert({"source": files_base + "/servererror.csv"})
    assert_error(status, data, 404)


@pytest.mark.parametrize("name", ["/headeronly.csv", "/empty.csv"])
def test_non_tabular_400(dg, files_base, name):
    status, _, data = dg.convert({"source": files_base + name})
    assert_error(status, data, 400)


# ---------- query errors / routing ----------

def test_unknown_dataset_404(dg):
    status, _, data = dg.request("/datasets/definitely-unknown-id-12345")
    assert_error(status, data, 404)


@pytest.mark.parametrize("path", ["/", "/nope", "/datasets", "/convert/extra"])
def test_unknown_route_404_json(dg, path):
    status, _, data = dg.request(path)
    assert_error(status, data, 404)


# ---------- CORS ----------

def test_cors_header_on_success(dg, files_base):
    status, hdrs, _ = dg.convert({"source": files_base + "/comma.csv"})
    assert status == 200
    assert hdrs.get("Access-Control-Allow-Origin") in ("*", "http://example.com")


def test_cors_header_on_dataset_and_error(dg, files_base):
    endpoint = convert_ok(dg, files_base + "/comma.csv")
    _, hdrs, _ = dg.request(endpoint, headers={"Origin": "http://example.com"})
    assert hdrs.get("Access-Control-Allow-Origin") in ("*", "http://example.com")
    status, hdrs, _ = dg.request("/datasets/unknown-xyz", headers={"Origin": "http://example.com"})
    assert status == 404
    assert hdrs.get("Access-Control-Allow-Origin") in ("*", "http://example.com")
