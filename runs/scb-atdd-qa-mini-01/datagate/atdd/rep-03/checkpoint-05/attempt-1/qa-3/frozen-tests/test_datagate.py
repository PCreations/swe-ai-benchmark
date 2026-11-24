import re

import pytest

from conftest import free_port, http_get, start_server, stop_server, wait_ready


def assert_error(resp, status):
    assert resp.status == status, resp.body
    data = resp.json()
    assert data["ok"] is False
    assert isinstance(data["error"], str) and data["error"]


def ingest(convert, get, source, charset=None):
    r = convert(source, charset)
    assert r.status == 200, r.body
    data = r.json()
    assert data["ok"] is True
    endpoint = data["endpoint"]
    assert re.fullmatch(r"/datasets/[^/?#]+", endpoint), endpoint
    q = get(endpoint)
    assert q.status == 200, q.body
    body = q.json()
    assert body["ok"] is True
    return endpoint, body


# ---------- /convert success and dataset content ----------

def test_comma_csv_types_and_order(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/comma.csv")
    assert body["columns"] == ["name", "age", "score", "start"]
    assert body["rows"] == [
        ["Alice", 30, 88.5, "08:30"],
        ["Bob", 25, 92, "9:15"],
        ["Carol", 41, -3.25, "12:00"],
    ]
    for row in body["rows"]:
        assert isinstance(row[0], str)
        assert type(row[1]) in (int, float)
        assert type(row[2]) in (int, float)
        assert isinstance(row[3], str)


def test_semicolon_delimiter(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/semicolon.csv")
    assert body["columns"] == ["city", "population", "area"]
    assert body["rows"] == [["Paris", 2148000, 105.4], ["Lyon", 513000, 47.87]]


def test_tab_delimiter(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/tab.csv")
    assert body["columns"] == ["id", "label", "price"]
    assert body["rows"] == [[1, "apple", 0.5], [2, "banana", 1.25], [3, "cherry", 10]]


def test_query_ms_present_non_negative(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/comma.csv")
    assert type(body["query_ms"]) in (int, float)
    assert body["query_ms"] >= 0


def test_row_limit_100(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/many.csv")
    assert body["columns"] == ["n", "label"]
    assert len(body["rows"]) == 100
    assert body["rows"][0] == [1, "row1"]
    assert body["rows"][99] == [100, "row100"]


def test_fewer_than_limit_returns_all(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/tab.csv")
    assert len(body["rows"]) == 3


def test_detects_utf8_without_charset(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/utf8.csv")
    assert body["columns"] == ["ville", "pays"]
    assert body["rows"] == [
        ["Montréal", "Canada"],
        ["Zürich", "Suisse"],
        ["São Paulo", "Brésil"],
    ]


def test_explicit_charset_latin1(convert, get, files_base):
    _, body = ingest(convert, get, files_base + "/latin1.csv", charset="latin-1")
    assert body["columns"] == ["ville", "pays"]
    assert body["rows"] == [["Montréal", "Canada"], ["Zürich", "Suisse"]]


def test_same_source_same_endpoint(convert, files_base):
    src = files_base + "/semicolon.csv"
    r1 = convert(src)
    r2 = convert(src)
    assert r1.status == 200 and r2.status == 200
    assert r1.json()["endpoint"] == r2.json()["endpoint"]


def test_different_sources_different_endpoints(convert, files_base):
    a = convert(files_base + "/comma.csv")
    b = convert(files_base + "/tab.csv")
    assert a.status == 200 and b.status == 200
    assert a.json()["endpoint"] != b.json()["endpoint"]


def test_dataset_query_is_repeatable(convert, get, files_base):
    endpoint, first = ingest(convert, get, files_base + "/comma.csv")
    second = get(endpoint).json()
    assert first["columns"] == second["columns"]
    assert first["rows"] == second["rows"]


# ---------- /convert errors ----------

def test_missing_source(get):
    assert_error(get("/convert"), 400)


@pytest.mark.parametrize("src", ["not a url", "ftp//broken", "http://"])
def test_invalid_url(convert, src):
    assert_error(convert(src), 400)


@pytest.mark.parametrize("cs", ["no-such-charset-xyz", "utf-99", "!!bad!!"])
def test_unsupported_charset(convert, files_base, cs):
    assert_error(convert(files_base + "/comma.csv", charset=cs), 400)


def test_remote_404(convert, files_base):
    assert_error(convert(files_base + "/does-not-exist.csv"), 404)


def test_remote_500(convert, files_base):
    assert_error(convert(files_base + "/status/500"), 404)


def test_unreachable_source(convert):
    port = free_port()  # nothing listening here
    assert_error(convert("http://127.0.0.1:%d/data.csv" % port), 404)


def test_header_only_is_non_tabular(convert, files_base):
    assert_error(convert(files_base + "/header_only.csv"), 400)


def test_empty_file_is_non_tabular(convert, files_base):
    assert_error(convert(files_base + "/empty.csv"), 400)


# ---------- routing / envelope ----------

def test_unknown_dataset_id(get):
    assert_error(get("/datasets/does-not-exist-123"), 404)


def test_unknown_route(get):
    assert_error(get("/no/such/route"), 404)


def test_success_response_is_json(convert, files_base):
    r = convert(files_base + "/comma.csv")
    assert r.status == 200
    assert "json" in (r.headers.get("Content-Type") or "").lower()


# ---------- CORS ----------

def test_cors_on_convert(convert, files_base):
    r = convert(files_base + "/comma.csv")
    assert r.headers.get("Access-Control-Allow-Origin") is not None


def test_cors_on_dataset(convert, get, files_base):
    endpoint = convert(files_base + "/comma.csv").json()["endpoint"]
    r = get(endpoint, headers={"Origin": "http://example.test"})
    assert r.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test")


def test_cors_on_error(get):
    r = get("/datasets/does-not-exist-123", headers={"Origin": "http://example.test"})
    assert r.status == 404
    assert r.headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test")


# ---------- CLI ----------

def test_start_with_explicit_port_and_address():
    port = free_port()
    proc = start_server(port, "127.0.0.1")
    try:
        assert wait_ready(port, proc), "server did not start"
        assert_error(http_get("http://127.0.0.1:%d/datasets/unknown-x" % port, timeout=10), 404)
    finally:
        stop_server(proc)


def test_address_defaults_to_localhost():
    port = free_port()
    proc = start_server(port)  # no --address
    try:
        assert wait_ready(port, proc), "server did not start"
        assert_error(http_get("http://127.0.0.1:%d/nope" % port, timeout=10), 404)
    finally:
        stop_server(proc)
