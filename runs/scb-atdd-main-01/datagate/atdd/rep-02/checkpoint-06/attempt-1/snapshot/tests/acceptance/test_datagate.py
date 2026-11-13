import math
import socket

import pytest

from conftest import free_port


def convert(dg, source, **extra):
    params = {"source": source}
    params.update(extra)
    return dg.get("/convert", params)


def load(dg, file_server, name, **extra):
    status, data, _ = convert(dg, f"{file_server}/{name}", **extra)
    assert status == 200, data
    assert data["ok"] is True
    endpoint = data["endpoint"]
    assert isinstance(endpoint, str) and endpoint.startswith("/datasets/")
    assert len(endpoint) > len("/datasets/")
    status, ds, _ = dg.get(endpoint)
    assert status == 200, ds
    assert ds["ok"] is True
    return endpoint, ds


def assert_error(status, data, expected):
    assert status == expected
    assert isinstance(data, dict), "error body must be JSON"
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ---------------------------------------------------------------- startup

def test_start_with_port_only_uses_default_address(launch):
    port = free_port()
    client, ready = launch(["--port", str(port)], port)
    assert ready
    status, data, _ = client.get("/no/such/route")
    assert_error(status, data, 404)


def test_start_default_port_8001(launch):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", 8001))
        except OSError:
            pytest.skip("port 8001 is in use")
    client, ready = launch([], 8001)
    assert ready
    status, data, _ = client.get("/no/such/route")
    assert_error(status, data, 404)


# ---------------------------------------------------------------- convert errors

def test_convert_missing_source(datagate):
    status, data, _ = datagate.get("/convert")
    assert_error(status, data, 400)


def test_convert_invalid_url(datagate):
    status, data, _ = convert(datagate, "not a url at all")
    assert_error(status, data, 400)


def test_convert_unsupported_charset(datagate, file_server):
    status, data, _ = convert(datagate, f"{file_server}/comma.csv", charset="no-such-charset-xyz")
    assert_error(status, data, 400)


def test_convert_remote_http_error(datagate, file_server):
    status, data, _ = convert(datagate, f"{file_server}/does-not-exist.csv")
    assert_error(status, data, 404)


def test_convert_unreachable_source(datagate):
    port = free_port()  # nothing listens here
    status, data, _ = convert(datagate, f"http://127.0.0.1:{port}/x.csv")
    assert_error(status, data, 404)


def test_convert_header_only_is_not_tabular(datagate, file_server):
    status, data, _ = convert(datagate, f"{file_server}/header_only.csv")
    assert_error(status, data, 400)


def test_convert_empty_file_is_not_tabular(datagate, file_server):
    status, data, _ = convert(datagate, f"{file_server}/empty.csv")
    assert_error(status, data, 400)


# ---------------------------------------------------------------- datasets

def test_comma_delimited(datagate, file_server):
    _, ds = load(datagate, file_server, "comma.csv")
    assert ds["columns"] == ["name", "age", "score"]
    assert ds["rows"] == [["Alice", 30, 88.5], ["Bob", 25, 92.25], ["Carol", 41, 70]]
    for row in ds["rows"]:
        assert isinstance(row[0], str)
        assert is_number(row[1]) and is_number(row[2])


def test_semicolon_delimited(datagate, file_server):
    _, ds = load(datagate, file_server, "semicolon.csv")
    assert ds["columns"] == ["city", "population", "area"]
    assert ds["rows"] == [["Paris", 2148000, 105.4], ["Lyon", 513000, 47.87]]


def test_tab_delimited(datagate, file_server):
    _, ds = load(datagate, file_server, "tab.csv")
    assert ds["columns"] == ["id", "label", "value"]
    assert ds["rows"] == [[1, "alpha", -3.5], [2, "beta", 7]]
    assert all(is_number(r[0]) and is_number(r[2]) for r in ds["rows"])


def test_time_values_remain_text(datagate, file_server):
    _, ds = load(datagate, file_server, "times.csv")
    assert ds["columns"] == ["event", "start", "end", "count"]
    assert ds["rows"] == [["Standup", "08:30", "9:15", 5], ["Lunch", "12:00", "13:00", 12]]
    for row in ds["rows"]:
        assert isinstance(row[1], str) and isinstance(row[2], str)
        assert is_number(row[3])


def test_row_limit_100(datagate, file_server):
    _, ds = load(datagate, file_server, "many.csv")
    assert ds["columns"] == ["n", "square", "word"]
    assert len(ds["rows"]) == 100
    assert ds["rows"][0] == [1, 1, "w1"]
    assert ds["rows"][99] == [100, 10000, "w100"]
    assert [r[0] for r in ds["rows"]] == list(range(1, 101))


def test_query_ms_non_negative(datagate, file_server):
    _, ds = load(datagate, file_server, "comma.csv")
    assert "query_ms" in ds
    assert is_number(ds["query_ms"])
    assert math.isfinite(ds["query_ms"]) and ds["query_ms"] >= 0


def test_same_source_same_endpoint(datagate, file_server):
    src = f"{file_server}/semicolon.csv"
    s1, d1, _ = convert(datagate, src)
    s2, d2, _ = convert(datagate, src)
    assert s1 == s2 == 200
    assert d1["endpoint"] == d2["endpoint"]


def test_different_sources_different_endpoints(datagate, file_server):
    e1, ds1 = load(datagate, file_server, "comma.csv")
    e2, ds2 = load(datagate, file_server, "tab.csv")
    assert e1 != e2
    assert ds1["columns"] != ds2["columns"]


def test_repeated_query_is_stable(datagate, file_server):
    endpoint, ds1 = load(datagate, file_server, "times.csv")
    _, ds2, _ = datagate.get(endpoint)
    assert ds1["columns"] == ds2["columns"]
    assert ds1["rows"] == ds2["rows"]


def test_explicit_charset_latin1(datagate, file_server):
    _, ds = load(datagate, file_server, "latin1.csv", charset="latin-1")
    assert ds["columns"] == ["nom", "ville"]
    assert ds["rows"] == [["René", "Montréal"], ["Zoë", "Besançon"]]


def test_detected_utf8(datagate, file_server):
    _, ds = load(datagate, file_server, "utf8.csv")
    assert ds["columns"] == ["nom", "ville"]
    assert ds["rows"] == [["René", "Montréal"], ["Zoë", "Besançon"]]


def test_detected_utf8_with_bom(datagate, file_server):
    _, ds = load(datagate, file_server, "utf8_bom.csv")
    assert ds["columns"] == ["nom", "ville"]
    assert ds["rows"] == [["René", "Montréal"], ["Zoë", "Besançon"]]


def test_unknown_dataset_id(datagate):
    status, data, _ = datagate.get("/datasets/this-id-does-not-exist")
    assert_error(status, data, 404)


def test_unknown_route(datagate):
    status, data, _ = datagate.get("/definitely/not/a/route")
    assert_error(status, data, 404)


# ---------------------------------------------------------------- CORS

def test_cors_on_success(datagate, file_server):
    status, _, headers = convert(datagate, f"{file_server}/comma.csv")
    assert status == 200
    assert headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test")


def test_cors_on_dataset(datagate, file_server):
    endpoint, _ = load(datagate, file_server, "comma.csv")
    _, _, headers = datagate.get(endpoint)
    assert headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test")


def test_cors_on_error(datagate):
    status, _, headers = datagate.get("/convert")
    assert status == 400
    assert headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test")


def test_json_content_type(datagate, file_server):
    endpoint, _ = load(datagate, file_server, "comma.csv")
    _, _, headers = datagate.get(endpoint)
    assert "application/json" in headers.get("Content-Type", "")
