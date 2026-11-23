import re

import pytest

from conftest import free_port, start_datagate, stop_datagate


def assert_error(status, body, expected):
    assert status == expected
    assert isinstance(body, dict)
    assert body.get("ok") is False
    assert isinstance(body.get("error"), str) and body["error"]


def load(dg, source, **extra):
    status, _, body = dg.convert(source, **extra)
    assert status == 200, body
    assert body["ok"] is True
    endpoint = body["endpoint"]
    assert re.fullmatch(r"/datasets/[^/?#]+", endpoint), endpoint
    status, _, data = dg.get(endpoint)
    assert status == 200, data
    assert data["ok"] is True
    return endpoint, data


# ---------- /convert success & identity ----------

def test_convert_returns_endpoint(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/comma.csv")
    assert status == 200
    assert body["ok"] is True
    assert body["endpoint"].startswith("/datasets/")


def test_same_source_same_endpoint(dg, fixture_server):
    _, _, a = dg.convert(fixture_server + "/comma.csv")
    _, _, b = dg.convert(fixture_server + "/comma.csv")
    assert a["endpoint"] == b["endpoint"]


def test_different_sources_different_endpoints(dg, fixture_server):
    _, _, a = dg.convert(fixture_server + "/comma.csv")
    _, _, b = dg.convert(fixture_server + "/other.csv")
    assert a["endpoint"] != b["endpoint"]


def test_same_source_same_endpoint_across_restarts(fixture_server):
    src = fixture_server + "/other.csv"
    endpoints = []
    for _ in range(2):
        inst = start_datagate()
        try:
            status, _, body = inst.convert(src)
            assert status == 200
            endpoints.append(body["endpoint"])
        finally:
            stop_datagate(inst.proc)
    assert endpoints[0] == endpoints[1]


# ---------- dataset content & types ----------

def test_comma_csv_columns_rows_and_types(dg, fixture_server):
    _, data = load(dg, fixture_server + "/comma.csv")
    assert data["columns"] == ["name", "age", "score", "start"]
    assert data["rows"] == [
        ["Alice", 30, 4.5, "08:30"],
        ["Bob", 25, 3.25, "9:15"],
        ["Smith, John", -7, 0.5, "12:00"],
    ]


def test_integer_and_decimal_are_json_numbers(dg, fixture_server):
    _, data = load(dg, fixture_server + "/comma.csv")
    row = data["rows"][0]
    assert isinstance(row[0], str)
    assert isinstance(row[1], int) and not isinstance(row[1], bool)
    assert isinstance(row[2], float)
    assert isinstance(row[3], str)


def test_semicolon_delimiter(dg, fixture_server):
    _, data = load(dg, fixture_server + "/semicolon.csv")
    assert data["columns"] == ["city", "population", "area"]
    assert data["rows"] == [["Paris", 2148000, 105.4], ["Lyon", 513000, 47.87]]


def test_tab_delimiter(dg, fixture_server):
    _, data = load(dg, fixture_server + "/tab.csv")
    assert data["columns"] == ["id", "label", "value"]
    assert data["rows"] == [[1, "foo", 10], [2, "bar", 20.5]]


def test_query_ms_present_non_negative(dg, fixture_server):
    _, data = load(dg, fixture_server + "/tab.csv")
    assert isinstance(data["query_ms"], (int, float))
    assert not isinstance(data["query_ms"], bool)
    assert data["query_ms"] >= 0


def test_row_limit_100_in_source_order(dg, fixture_server):
    _, data = load(dg, fixture_server + "/big.csv")
    assert data["columns"] == ["n", "square", "tag"]
    assert len(data["rows"]) == 100
    assert data["rows"] == [[i, i * i, f"t{i}"] for i in range(1, 101)]


def test_query_is_repeatable(dg, fixture_server):
    endpoint, first = load(dg, fixture_server + "/semicolon.csv")
    _, _, second = dg.get(endpoint)
    assert first["columns"] == second["columns"]
    assert first["rows"] == second["rows"]


# ---------- charset ----------

def test_explicit_charset_latin1(dg, fixture_server):
    _, data = load(dg, fixture_server + "/latin1.csv", charset="latin-1")
    assert data["columns"] == ["nom", "ville"]
    assert data["rows"] == [["José", "Besançon"], ["Renée", "Orléans"]]


def test_explicit_charset_utf8(dg, fixture_server):
    _, data = load(dg, fixture_server + "/utf8.csv", charset="utf-8")
    assert data["rows"] == [["José", "Besançon"], ["Renée", "Orléans"]]


def test_detected_charset_utf8(dg, fixture_server):
    _, data = load(dg, fixture_server + "/utf8.csv")
    assert data["columns"] == ["nom", "ville"]
    assert data["rows"] == [["José", "Besançon"], ["Renée", "Orléans"]]


def test_utf8_bom_is_not_part_of_header(dg, fixture_server):
    _, data = load(dg, fixture_server + "/bom.csv")
    assert data["columns"] == ["code", "label"]
    assert data["rows"] == [["A1", "Première"], ["B2", "Deuxième"]]


def test_unsupported_charset(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/comma.csv", charset="no-such-charset-xyz")
    assert_error(status, body, 400)


def test_malformed_charset(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/comma.csv", charset="%%%;;")
    assert_error(status, body, 400)


# ---------- /convert errors ----------

def test_missing_source(dg):
    status, _, body = dg.get("/convert")
    assert_error(status, body, 400)


def test_invalid_url(dg):
    status, _, body = dg.convert("not a url")
    assert_error(status, body, 400)


def test_unreachable_source(dg):
    port = free_port()
    status, _, body = dg.convert(f"http://127.0.0.1:{port}/data.csv")
    assert_error(status, body, 404)


def test_remote_404(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/missing.csv")
    assert_error(status, body, 404)


def test_remote_500(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/error500")
    assert_error(status, body, 404)


def test_binary_content_is_non_tabular(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/binary.bin")
    assert_error(status, body, 400)


def test_header_only_is_non_tabular(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/header_only.csv")
    assert_error(status, body, 400)


def test_empty_file_is_non_tabular(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/empty.csv")
    assert_error(status, body, 400)


# ---------- routing / envelope / CORS ----------

def test_unknown_dataset(dg):
    status, _, body = dg.get("/datasets/does-not-exist-123")
    assert_error(status, body, 404)


def test_unknown_route(dg):
    status, _, body = dg.get("/nope/nothing")
    assert_error(status, body, 404)


def test_cors_header_on_success(dg, fixture_server):
    _, headers, _ = dg.convert(fixture_server + "/comma.csv")
    assert headers.get("Access-Control-Allow-Origin") is not None


def test_cors_header_on_error(dg):
    _, headers, _ = dg.get("/convert")
    assert headers.get("Access-Control-Allow-Origin") is not None


def test_cors_header_on_dataset(dg, fixture_server):
    _, _, body = dg.convert(fixture_server + "/tab.csv")
    _, headers, _ = dg.get(body["endpoint"])
    assert headers.get("Access-Control-Allow-Origin") is not None


def test_default_address_is_localhost(fixture_server):
    inst = start_datagate()  # no --address
    try:
        status, _, body = inst.convert(fixture_server + "/other.csv")
        assert status == 200
        assert body["ok"] is True
    finally:
        stop_datagate(inst.proc)


# ---------- QA round 1: whitespace preservation ----------

def test_preserves_header_and_time_whitespace(dg, fixture_server):
    # Header names and text (time-like) values are stored as in the source,
    # without trimming surrounding whitespace.
    _, data = load(dg, fixture_server + "/whitespace.csv")
    assert data["columns"] == [" name ", "time"]
    assert data["rows"] == [
        ["Alice", " 08:30 "],
        ["Bob", "9:15 "],
    ]
