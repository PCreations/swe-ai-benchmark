import pytest


def assert_error(status, body, expected_status):
    assert status == expected_status, body
    assert isinstance(body, dict), body
    assert body.get("ok") is False
    assert isinstance(body.get("error"), str) and body["error"]


# ---------------------------------------------------------------- convert

def test_convert_success_envelope(client, csv_base):
    status, _, body = client.convert(csv_base + "/comma.csv")
    assert status == 200, body
    assert body["ok"] is True
    assert isinstance(body["endpoint"], str)
    assert body["endpoint"].startswith("/datasets/")
    assert len(body["endpoint"]) > len("/datasets/")


def test_convert_same_source_same_endpoint(client, csv_base):
    src = csv_base + "/semicolon.csv"
    s1, _, b1 = client.convert(src)
    s2, _, b2 = client.convert(src)
    assert s1 == 200 and s2 == 200
    assert b1["endpoint"] == b2["endpoint"]


def test_convert_different_sources_different_endpoints(client, csv_base):
    _, _, b1 = client.convert(csv_base + "/comma.csv")
    _, _, b2 = client.convert(csv_base + "/tab.csv")
    assert b1["endpoint"] != b2["endpoint"]


def test_convert_missing_source(client):
    status, _, body = client.get("/convert")
    assert_error(status, body, 400)


@pytest.mark.parametrize("bad", ["not a url", "just-text", "http://"])
def test_convert_invalid_url(client, bad):
    status, _, body = client.convert(bad)
    assert_error(status, body, 400)


@pytest.mark.parametrize("charset", ["not-a-real-charset", "utf-99", "%%%"])
def test_convert_unsupported_charset(client, csv_base, charset):
    status, _, body = client.convert(csv_base + "/comma.csv", charset=charset)
    assert_error(status, body, 400)


def test_convert_unreachable_source(client, closed_port):
    status, _, body = client.convert(
        "http://127.0.0.1:%d/nothing.csv" % closed_port)
    assert_error(status, body, 404)


def test_convert_remote_404(client, csv_base):
    status, _, body = client.convert(csv_base + "/does-not-exist.csv")
    assert_error(status, body, 404)


def test_convert_remote_500(client, csv_base):
    status, _, body = client.convert(csv_base + "/error500.csv")
    assert_error(status, body, 404)


def test_convert_header_only_is_non_tabular(client, csv_base):
    status, _, body = client.convert(csv_base + "/header_only.csv")
    assert_error(status, body, 400)


def test_convert_empty_file_is_non_tabular(client, csv_base):
    status, _, body = client.convert(csv_base + "/empty.csv")
    assert_error(status, body, 400)


# ---------------------------------------------------------------- datasets

def test_comma_dataset_contents_and_types(client, csv_base):
    data = client.load(csv_base + "/comma.csv")
    assert data["columns"] == ["name", "age", "score", "city"]
    assert data["rows"] == [
        ["Alice", 30, 88.5, "Paris"],
        ["Smith, John", 45, 72.25, "New York"],
        ["Bob", -7, 0.5, "Berlin"],
    ]
    for row in data["rows"]:
        assert isinstance(row[0], str)
        assert isinstance(row[1], int) and not isinstance(row[1], bool)
        assert isinstance(row[2], float)
        assert isinstance(row[3], str)


def test_semicolon_delimiter(client, csv_base):
    data = client.load(csv_base + "/semicolon.csv")
    assert data["columns"] == ["product", "qty", "price"]
    assert data["rows"] == [["Apple", 3, 1.25], ["Pear", 10, 0.99]]


def test_tab_delimiter(client, csv_base):
    data = client.load(csv_base + "/tab.csv")
    assert data["columns"] == ["id", "label", "value"]
    assert data["rows"] == [[1, "first", 10.5], [2, "second", 20]]


def test_time_values_remain_text(client, csv_base):
    data = client.load(csv_base + "/times.csv")
    assert data["columns"] == ["event", "start", "end"]
    assert data["rows"] == [
        ["Standup", "08:30", "9:15"],
        ["Lunch", "12:00", "13:00"],
    ]


def test_utf8_detected(client, csv_base):
    data = client.load(csv_base + "/utf8.csv")
    assert data["columns"] == ["city", "country"]
    assert data["rows"] == [
        ["Zürich", "Schweiz"],
        ["München", "Deutschland"],
        ["São Paulo", "Brasil"],
    ]


def test_utf8_bom_detected(client, csv_base):
    data = client.load(csv_base + "/utf8bom.csv")
    assert data["columns"] == ["city", "population"]
    assert data["rows"] == [["Köln", 1080000]]


def test_explicit_latin1_charset(client, csv_base):
    data = client.load(csv_base + "/latin1.csv", charset="latin-1")
    assert data["columns"] == ["word", "meaning"]
    assert data["rows"] == [
        ["café", "coffee"],
        ["naïve", "innocent"],
    ]


def test_explicit_utf8_charset(client, csv_base):
    data = client.load(csv_base + "/utf8.csv", charset="utf-8")
    assert data["rows"][0] == ["Zürich", "Schweiz"]


def test_row_limit_100(client, csv_base):
    data = client.load(csv_base + "/many.csv")
    assert data["columns"] == ["n", "square"]
    assert len(data["rows"]) == 100
    assert data["rows"] == [[i, i * i] for i in range(1, 101)]


def test_fewer_rows_returns_all(client, csv_base):
    data = client.load(csv_base + "/few.csv")
    assert data["rows"] == [[i, "row%d" % i] for i in range(1, 6)]


def test_query_ms_non_negative(client, csv_base):
    data = client.load(csv_base + "/comma.csv")
    assert "query_ms" in data
    q = data["query_ms"]
    assert isinstance(q, (int, float)) and not isinstance(q, bool)
    assert q >= 0


def test_query_is_deterministic(client, csv_base):
    a = client.load(csv_base + "/comma.csv")
    b = client.load(csv_base + "/comma.csv")
    assert a["columns"] == b["columns"]
    assert a["rows"] == b["rows"]


def test_unknown_dataset_404(client):
    status, _, body = client.get("/datasets/definitely-unknown-id-12345")
    assert_error(status, body, 404)


# ---------------------------------------------------------------- routing / CORS

def test_unknown_route_404_json(client):
    status, _, body = client.get("/no/such/route")
    assert_error(status, body, 404)


def test_cors_header_on_success(client, csv_base):
    status, headers, _ = client.get(
        "/convert", {"source": csv_base + "/comma.csv"},
        headers={"Origin": "http://example.test"})
    assert status == 200
    assert headers.get("Access-Control-Allow-Origin") in (
        "*", "http://example.test")


def test_cors_header_on_dataset(client, csv_base):
    _, _, body = client.convert(csv_base + "/comma.csv")
    status, headers, _ = client.get(
        body["endpoint"], headers={"Origin": "http://example.test"})
    assert status == 200
    assert headers.get("Access-Control-Allow-Origin") in (
        "*", "http://example.test")


def test_cors_header_on_error(client):
    status, headers, _ = client.get(
        "/convert", headers={"Origin": "http://example.test"})
    assert status == 400
    assert headers.get("Access-Control-Allow-Origin") in (
        "*", "http://example.test")


# ---------------------------------------------------------------- QA round 1

def test_preserves_header_and_time_whitespace(client, csv_base):
    data = client.load(csv_base + "/spaced_header.csv")
    assert data["columns"] == [" name ", "time"]
    assert data["rows"] == [["Alice", " 08:30 "], ["Bob", "09:15"]]
