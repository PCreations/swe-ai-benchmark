import json
import re

from conftest import free_port, http_get, start_server, stop_server


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


# ---------- startup ----------

def test_start_with_explicit_port_and_address(file_server):
    port = free_port()
    proc = start_server(port, "127.0.0.1")
    try:
        r = http_get(f"http://127.0.0.1:{port}/convert?source={file_server}/small.csv")
        assert r.status == 200
        assert r.json()["ok"] is True
    finally:
        stop_server(proc)


# ---------- /convert success ----------

def test_convert_returns_endpoint(convert, file_server):
    r = convert(f"{file_server}/comma.csv")
    assert r.status == 200
    body = r.json()
    assert body["ok"] is True
    assert re.fullmatch(r"/datasets/[^/?#\s]+", body["endpoint"])
    assert r.headers.get("Content-Type", "").startswith("application/json")


def test_convert_same_source_same_endpoint(convert, file_server):
    a = convert(f"{file_server}/small.csv").json()["endpoint"]
    b = convert(f"{file_server}/small.csv").json()["endpoint"]
    assert a == b


def test_convert_different_sources_different_endpoints(convert, file_server):
    a = convert(f"{file_server}/small.csv").json()["endpoint"]
    b = convert(f"{file_server}/small2.csv").json()["endpoint"]
    assert a != b


def test_same_source_same_id_across_restarts(file_server):
    endpoints = []
    for _ in range(2):
        port = free_port()
        proc = start_server(port)
        try:
            r = http_get(f"http://127.0.0.1:{port}/convert?source={file_server}/small.csv")
            assert r.status == 200
            endpoints.append(r.json()["endpoint"])
        finally:
            stop_server(proc)
    assert endpoints[0] == endpoints[1]


# ---------- /convert errors ----------

def test_convert_missing_source(convert):
    assert_error(convert(), 400)


def test_convert_invalid_url(convert):
    assert_error(convert("not a url"), 400)


def test_convert_invalid_url_no_scheme(convert):
    assert_error(convert("::::"), 400)


def test_convert_unsupported_charset(convert, file_server):
    assert_error(convert(f"{file_server}/comma.csv", charset="no-such-charset-xyz"), 400)


def test_convert_unreachable_source(convert):
    port = free_port()
    assert_error(convert(f"http://127.0.0.1:{port}/data.csv"), 404)


def test_convert_remote_404(convert, file_server):
    assert_error(convert(f"{file_server}/does-not-exist.csv"), 404)


def test_convert_remote_500(convert, file_server):
    assert_error(convert(f"{file_server}/error500"), 404)


def test_convert_header_only_is_non_tabular(convert, file_server):
    assert_error(convert(f"{file_server}/header_only.csv"), 400)


def test_convert_empty_is_non_tabular(convert, file_server):
    assert_error(convert(f"{file_server}/empty.csv"), 400)


# ---------- /datasets ----------

def test_dataset_comma_types_and_order(load, file_server):
    d = load(f"{file_server}/comma.csv")
    assert d["ok"] is True
    assert d["columns"] == ["name", "age", "score", "start"]
    assert d["rows"] == [
        ["Alice", 30, 88.5, "08:30"],
        ["Bob", 25, 92.25, "9:15"],
        ["Carol", 41, -3.5, "12:00"],
    ]


def test_dataset_number_json_types(server, convert, file_server):
    ep = convert(f"{file_server}/comma.csv").json()["endpoint"]
    raw = http_get(server + ep).body.decode("utf-8")
    d = json.loads(raw)
    age = d["rows"][0][1]
    score = d["rows"][0][2]
    assert isinstance(age, int) and not isinstance(age, bool)
    assert isinstance(score, float)
    assert all(isinstance(r[3], str) for r in d["rows"])
    assert all(isinstance(r[0], str) for r in d["rows"])


def test_dataset_semicolon(load, file_server):
    d = load(f"{file_server}/semicolon.csv")
    assert d["columns"] == ["city", "population", "area"]
    assert d["rows"] == [["Paris", 2148000, 105.4], ["Lyon", 513000, 47.87]]


def test_dataset_tab(load, file_server):
    d = load(f"{file_server}/tab.tsv")
    assert d["columns"] == ["id", "label", "value"]
    assert d["rows"] == [[1, "first", 10], [2, "second", 20]]


def test_dataset_quoted_fields(load, file_server):
    d = load(f"{file_server}/quoted.csv")
    assert d["columns"] == ["person", "city"]
    assert d["rows"] == [["Smith, John", "Boston"], ["Doe, Jane", "New York, NY"]]


def test_dataset_utf8_detected(load, file_server):
    d = load(f"{file_server}/utf8.csv")
    assert d["columns"] == ["nom", "ville", "note"]
    assert d["rows"] == [
        ["Zoë", "Besançon", 1],
        ["Jérôme", "Orléans", 2],
        ["Ågot", "Tromsø", 3],
        ["Müller", "Köln", 4],
    ]


def test_dataset_explicit_latin1_charset(load, file_server):
    d = load(f"{file_server}/latin1.csv", charset="latin-1")
    assert d["columns"] == ["nom", "ville"]
    assert d["rows"] == [["Zoé", "Besançon"], ["Jérôme", "Orléans"]]


def test_dataset_row_limit_100(load, file_server):
    d = load(f"{file_server}/big.csv")
    assert d["columns"] == ["n", "square", "tag"]
    assert len(d["rows"]) == 100
    assert d["rows"] == [[i, i * i, f"row{i}"] for i in range(1, 101)]


def test_dataset_query_ms(load, file_server):
    d = load(f"{file_server}/small.csv")
    q = d["query_ms"]
    assert isinstance(q, (int, float)) and not isinstance(q, bool)
    assert q >= 0
    assert d["rows"] == [[1, 2]]


def test_dataset_repeat_query_stable(server, convert, file_server):
    ep = convert(f"{file_server}/comma.csv").json()["endpoint"]
    a = http_get(server + ep).json()
    b = http_get(server + ep).json()
    assert a["columns"] == b["columns"]
    assert a["rows"] == b["rows"]


def test_dataset_unknown_id(server, get):
    assert_error(get(f"{server}/datasets/this-id-does-not-exist"), 404)


# ---------- routing / envelope ----------

def test_unknown_route_404_json(server, get):
    assert_error(get(f"{server}/no/such/route"), 404)


def test_root_unknown_route_404_json(server, get):
    assert_error(get(f"{server}/"), 404)


# ---------- CORS ----------

def test_cors_on_success(server, convert, file_server):
    r = convert(f"{file_server}/small.csv")
    assert r.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.com")
    ep = r.json()["endpoint"]
    d = http_get(server + ep, headers={"Origin": "http://example.com"})
    assert d.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.com")


def test_cors_on_error(server, get):
    r = get(f"{server}/datasets/unknown-id", headers={"Origin": "http://example.com"})
    assert r.status == 404
    assert r.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.com")


def test_cors_preflight(server, get):
    r = get(
        f"{server}/convert",
        method="OPTIONS",
        headers={
            "Origin": "http://example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert 200 <= r.status < 300
    assert r.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.com")
