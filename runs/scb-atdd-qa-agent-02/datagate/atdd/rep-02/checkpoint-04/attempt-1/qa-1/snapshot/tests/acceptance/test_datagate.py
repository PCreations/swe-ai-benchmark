"""Acceptance tests for datagate checkpoint 1 (public HTTP interface only)."""

import urllib.parse

import pytest


def convert(get, base, source, charset=None):
    params = {"source": source}
    if charset is not None:
        params["charset"] = charset
    return get(f"{base}/convert?{urllib.parse.urlencode(params)}")


def assert_error(resp, status):
    assert resp.status == status, resp.body
    data = resp.json()
    assert data["ok"] is False
    assert isinstance(data["error"], str) and data["error"]


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def load(get, base, source, charset=None):
    r = convert(get, base, source, charset)
    assert r.status == 200, r.body
    data = r.json()
    assert data["ok"] is True
    endpoint = data["endpoint"]
    assert endpoint.startswith("/datasets/")
    assert len(endpoint) > len("/datasets/")
    q = get(base + endpoint)
    assert q.status == 200, q.body
    payload = q.json()
    assert payload["ok"] is True
    return endpoint, payload


# ---------------------------------------------------------------- ingestion

def test_convert_returns_endpoint(datagate, file_server, get):
    r = convert(get, datagate, file_server + "/comma.csv")
    assert r.status == 200
    data = r.json()
    assert data["ok"] is True
    assert data["endpoint"].startswith("/datasets/")


def test_convert_same_source_same_endpoint(datagate, file_server, get):
    src = file_server + "/same.csv"
    e1 = convert(get, datagate, src).json()["endpoint"]
    e2 = convert(get, datagate, src).json()["endpoint"]
    assert e1 == e2


def test_convert_different_sources_different_endpoints(datagate, file_server, get):
    e1 = convert(get, datagate, file_server + "/same.csv").json()["endpoint"]
    e2 = convert(get, datagate, file_server + "/other.csv").json()["endpoint"]
    assert e1 != e2
    p1 = get(datagate + e1).json()
    p2 = get(datagate + e2).json()
    assert p1["rows"] == [["a", 1]]
    assert p2["rows"] == [["b", 2]]


def test_convert_missing_source(datagate, get):
    assert_error(get(f"{datagate}/convert"), 400)


@pytest.mark.parametrize("bad", ["not a url", "ftp//nothing", "://missing-scheme"])
def test_convert_invalid_url(datagate, get, bad):
    assert_error(convert(get, datagate, bad), 400)


def test_convert_unsupported_charset(datagate, file_server, get):
    r = convert(get, datagate, file_server + "/comma.csv", charset="no-such-charset-xyz")
    assert_error(r, 400)


def test_convert_remote_404(datagate, file_server, get):
    assert_error(convert(get, datagate, file_server + "/does-not-exist.csv"), 404)


def test_convert_remote_500(datagate, file_server, get):
    assert_error(convert(get, datagate, file_server + "/error500"), 404)


def test_convert_unreachable_source(datagate, closed_port, get):
    r = convert(get, datagate, f"http://127.0.0.1:{closed_port}/data.csv")
    assert_error(r, 404)


def test_convert_header_only_is_non_tabular(datagate, file_server, get):
    assert_error(convert(get, datagate, file_server + "/headeronly.csv"), 400)


def test_convert_empty_file_is_non_tabular(datagate, file_server, get):
    assert_error(convert(get, datagate, file_server + "/empty.csv"), 400)


# ---------------------------------------------------------------- dataset query

def test_comma_dataset_columns_rows_types(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/comma.csv")
    assert p["columns"] == ["name", "age", "score", "city"]
    assert p["rows"] == [
        ["Alice", 30, 88.5, "Paris"],
        ["Bob", 25, 92.25, "Berlin"],
        ["Carol", 41, 70, "Madrid"],
    ]
    for row in p["rows"]:
        assert isinstance(row[0], str)
        assert is_number(row[1])
        assert is_number(row[2])
        assert isinstance(row[3], str)


def test_query_ms_present_non_negative(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/comma.csv")
    assert is_number(p["query_ms"])
    assert p["query_ms"] >= 0


def test_semicolon_delimiter(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/semicolon.csv")
    assert p["columns"] == ["product", "qty", "price"]
    assert p["rows"] == [["apple", 3, 1.5], ["pear", 10, 0.75]]
    assert all(is_number(r[1]) and is_number(r[2]) for r in p["rows"])


def test_tab_delimiter(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/tab.tsv")
    assert p["columns"] == ["id", "color", "weight"]
    assert p["rows"] == [[1, "red", 2.5], [2, "blue", 4]]
    assert all(is_number(r[0]) and is_number(r[2]) for r in p["rows"])


def test_time_like_values_remain_text(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/times.csv")
    assert p["columns"] == ["event", "start", "end", "room"]
    assert p["rows"] == [
        ["standup", "08:30", "9:15", 12],
        ["lunch", "12:00", "13:00", 7],
    ]
    for row in p["rows"]:
        assert isinstance(row[1], str)
        assert isinstance(row[2], str)
        assert is_number(row[3])


def test_quoted_fields(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/quoted.csv")
    assert p["columns"] == ["name", "note", "n"]
    assert p["rows"] == [["Smith, John", 'said "hi"', 1], ["Doe", "plain", 2]]


def test_row_limit_100_in_source_order(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/many.csv")
    assert p["columns"] == ["idx", "label"]
    assert len(p["rows"]) == 100
    assert p["rows"] == [[i, f"row{i}"] for i in range(1, 101)]


def test_query_is_repeatable(datagate, file_server, get):
    endpoint, p1 = load(get, datagate, file_server + "/comma.csv")
    p2 = get(datagate + endpoint).json()
    assert p1["columns"] == p2["columns"]
    assert p1["rows"] == p2["rows"]


def test_utf8_detected_without_charset(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/utf8.csv")
    assert p["columns"] == ["ville", "habitants"]
    assert p["rows"] == [
        ["Zürich", 421878],
        ["Café-sur-Mer", 1200],
        ["Ærøskøbing", 950],
    ]


def test_utf8_bom_not_in_header(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/utf8bom.csv")
    assert p["columns"] == ["col_a", "col_b"]
    assert p["rows"] == [["x", 1], ["y", 2]]


def test_explicit_latin1_charset(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/latin1.csv", charset="latin-1")
    assert p["columns"] == ["nom", "valeur"]
    assert p["rows"] == [["café", 1], ["crème brûlée", 2], ["garçon", 3]]


def test_unknown_dataset_404(datagate, get):
    assert_error(get(f"{datagate}/datasets/definitely-unknown-id-0000"), 404)


# ---------------------------------------------------------------- envelope / routing / CORS

def test_unknown_route_404_json(datagate, get):
    assert_error(get(f"{datagate}/no/such/route"), 404)


def test_cors_header_on_success(datagate, file_server, get):
    r = convert(get, datagate, file_server + "/comma.csv")
    assert r.status == 200
    assert r.headers.get("Access-Control-Allow-Origin")
    q = get(datagate + r.json()["endpoint"], headers={"Origin": "http://example.test"})
    assert q.headers.get("Access-Control-Allow-Origin")


def test_cors_header_on_error(datagate, get):
    r = get(f"{datagate}/convert", headers={"Origin": "http://example.test"})
    assert r.status == 400
    assert r.headers.get("Access-Control-Allow-Origin")


def test_json_content_type(datagate, get):
    r = get(f"{datagate}/no/such/route")
    assert "application/json" in (r.headers.get("Content-Type") or "")
