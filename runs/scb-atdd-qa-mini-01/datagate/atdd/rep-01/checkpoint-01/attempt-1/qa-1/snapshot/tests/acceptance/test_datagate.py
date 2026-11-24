import re

import pytest

from conftest import free_port

ENDPOINT_RE = re.compile(r"^/datasets/[^/?#\s]+$")


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ---------- /convert success ----------

def test_convert_returns_dataset_endpoint(server, file_server):
    r = server.convert(source=f"{file_server}/basic.csv")
    assert r.status == 200, r.body
    body = r.json()
    assert body["ok"] is True
    assert ENDPOINT_RE.match(body["endpoint"]), body


def test_convert_same_source_same_endpoint(server, file_server):
    src = f"{file_server}/semicolon.csv"
    a = server.convert(source=src).json()["endpoint"]
    b = server.convert(source=src).json()["endpoint"]
    assert a == b


def test_different_sources_different_endpoints(server, file_server):
    a = server.convert(source=f"{file_server}/basic.csv").json()["endpoint"]
    b = server.convert(source=f"{file_server}/tab.tsv").json()["endpoint"]
    assert a != b


def test_same_source_same_endpoint_across_instances(server, make_server, file_server):
    src = f"{file_server}/quoted.csv"
    a = server.convert(source=src).json()["endpoint"]
    other = make_server()
    b = other.convert(source=src).json()["endpoint"]
    assert a == b


# ---------- dataset query ----------

def test_dataset_columns_rows_and_types(server, file_server):
    d = server.load(f"{file_server}/basic.csv")
    assert d["ok"] is True
    assert d["columns"] == ["name", "age", "score", "start"]
    assert d["rows"] == [
        ["Alice", 30, 88.5, "08:30"],
        ["Bob", 25, 92.25, "9:15"],
        ["Carol", 41, -3.5, "12:00"],
    ]
    for row in d["rows"]:
        assert isinstance(row[0], str)
        assert is_number(row[1]) and is_number(row[2])
        assert isinstance(row[3], str)


def test_query_ms_non_negative(server, file_server):
    d = server.load(f"{file_server}/basic.csv")
    assert is_number(d["query_ms"])
    assert d["query_ms"] >= 0


def test_semicolon_delimiter(server, file_server):
    d = server.load(f"{file_server}/semicolon.csv")
    assert d["columns"] == ["city", "population", "area"]
    assert d["rows"] == [["Paris", 2148000, 105.4], ["Lyon", 513000, 47.87]]


def test_tab_delimiter(server, file_server):
    d = server.load(f"{file_server}/tab.tsv")
    assert d["columns"] == ["id", "label", "value"]
    assert d["rows"] == [[1, "alpha", 1.5], [2, "beta", 2.5]]


def test_quoted_fields_with_delimiter(server, file_server):
    d = server.load(f"{file_server}/quoted.csv")
    assert d["columns"] == ["product", "description", "price"]
    assert d["rows"] == [["Widget", "Small, blue", 10], ["Gadget", "Large, red", 20.5]]


def test_row_limit_100_in_source_order(server, file_server):
    d = server.load(f"{file_server}/big.csv")
    assert d["columns"] == ["n", "label"]
    assert len(d["rows"]) == 100
    assert d["rows"] == [[i, f"row{i}"] for i in range(1, 101)]


def test_repeated_query_is_deterministic(server, file_server):
    a = server.load(f"{file_server}/basic.csv")
    b = server.load(f"{file_server}/basic.csv")
    assert a["columns"] == b["columns"]
    assert a["rows"] == b["rows"]


def test_unknown_dataset_404(server):
    assert_error(server.get("/datasets/does-not-exist-12345"), 404)


# ---------- encoding ----------

def test_utf8_detected(server, file_server):
    d = server.load(f"{file_server}/utf8.csv")
    assert d["columns"] == ["ville", "mot"]
    assert d["rows"] == [["Montréal", "café"], ["Zürich", "Grüße"], ["Kraków", "żółć"]]


def test_explicit_charset_latin1(server, file_server):
    d = server.load(f"{file_server}/latin1.csv", charset="latin-1")
    assert d["columns"] == ["nom", "description"]
    assert len(d["rows"]) == 20
    assert d["rows"][0][0] == "Élève1"
    assert "garçon" in d["rows"][0][1] and "crème brûlée" in d["rows"][0][1]


def test_explicit_charset_utf8(server, file_server):
    d = server.load(f"{file_server}/utf8.csv", charset="utf-8")
    assert d["rows"][0] == ["Montréal", "café"]


def test_latin1_detected_without_charset(server, file_server):
    d = server.load(f"{file_server}/latin1.csv")
    assert d["rows"][0][0] == "Élève1"
    assert "garçon" in d["rows"][0][1]


@pytest.mark.parametrize("charset", ["not-a-charset", "utf-99", "???"])
def test_unsupported_charset_400(server, file_server, charset):
    assert_error(server.convert(source=f"{file_server}/basic.csv", charset=charset), 400)


# ---------- /convert errors ----------

def test_missing_source_400(server):
    assert_error(server.convert(), 400)


@pytest.mark.parametrize("src", ["not a url", "ftp//broken", "http://"])
def test_invalid_url_400(server, src):
    assert_error(server.convert(source=src), 400)


def test_remote_http_error_404(server, file_server):
    assert_error(server.convert(source=f"{file_server}/missing-file.csv"), 404)


def test_unreachable_source_404(server):
    port = free_port()
    assert_error(server.convert(source=f"http://127.0.0.1:{port}/data.csv"), 404)


@pytest.mark.parametrize("name", ["header_only.csv", "empty.csv", "prose.txt"])
def test_non_tabular_400(server, file_server, name):
    assert_error(server.convert(source=f"{file_server}/{name}"), 400)


# ---------- routing / envelope / CORS ----------

def test_unknown_route_404_json(server):
    assert_error(server.get("/no/such/route"), 404)


def test_cors_header_on_success(server, file_server):
    r = server.convert(source=f"{file_server}/basic.csv")
    assert r.headers.get("Access-Control-Allow-Origin")
    d = server.get(r.json()["endpoint"])
    assert d.headers.get("Access-Control-Allow-Origin")


def test_cors_header_on_error(server):
    r = server.convert()
    assert r.headers.get("Access-Control-Allow-Origin")


def test_responses_are_json(server, file_server):
    r = server.convert(source=f"{file_server}/basic.csv")
    assert "application/json" in r.headers.get("Content-Type", "")


# ---------- QA round 1: whitespace preservation ----------

def test_preserves_header_and_time_whitespace(server, file_server):
    d = server.load(f"{file_server}/whitespace.csv")
    assert d["ok"] is True
    assert d["columns"] == [" name ", "time"]
    assert d["rows"] == [
        ["Alice", " 08:30 "],
        ["Bob", "9:15  "],
    ]
