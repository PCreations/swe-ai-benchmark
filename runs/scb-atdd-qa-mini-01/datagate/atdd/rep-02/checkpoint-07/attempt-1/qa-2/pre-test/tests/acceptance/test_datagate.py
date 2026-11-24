"""Acceptance tests for datagate checkpoint 1 (/convert and /datasets/<id>)."""
import pytest

from conftest import free_port


def src(remote, name):
    return "%s/files/%s" % (remote, name)


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# --------------------------------------------------------------------- convert

def test_convert_success_envelope(client, remote):
    r = client.convert(src(remote, "comma.csv"))
    assert r.status == 200
    assert r.headers.get("Content-Type", "").startswith("application/json")
    body = r.json()
    assert body["ok"] is True
    assert isinstance(body["endpoint"], str)
    assert body["endpoint"].startswith("/datasets/")
    assert len(body["endpoint"]) > len("/datasets/")


def test_convert_same_source_same_endpoint(client, remote):
    a = client.convert(src(remote, "semicolon.csv")).json()
    b = client.convert(src(remote, "semicolon.csv")).json()
    assert a["ok"] and b["ok"]
    assert a["endpoint"] == b["endpoint"]


def test_convert_different_sources_different_endpoints(client, remote):
    a = client.convert(src(remote, "comma.csv")).json()
    b = client.convert(src(remote, "tab.csv")).json()
    assert a["endpoint"] != b["endpoint"]


def test_convert_missing_source(client):
    assert_error(client.get("/convert"), 400)


@pytest.mark.parametrize("bad", ["not a url", "http://", "just-text"])
def test_convert_invalid_url(client, bad):
    assert_error(client.convert(bad), 400)


@pytest.mark.parametrize("charset", ["not-a-real-charset-xyz", "utf 8 !!"])
def test_convert_unsupported_charset(client, remote, charset):
    assert_error(client.convert(src(remote, "comma.csv"), charset=charset), 400)


def test_convert_remote_404(client, remote):
    assert_error(client.convert(remote + "/status/404"), 404)


def test_convert_remote_500(client, remote):
    assert_error(client.convert(remote + "/status/500"), 404)


def test_convert_missing_remote_file(client, remote):
    assert_error(client.convert(src(remote, "does-not-exist.csv")), 404)


def test_convert_unreachable_source(client):
    port = free_port()  # closed port: connection refused
    assert_error(client.convert("http://127.0.0.1:%d/data.csv" % port), 404)


def test_convert_header_only_is_not_tabular(client, remote):
    assert_error(client.convert(src(remote, "header_only.csv")), 400)


def test_convert_empty_file_is_not_tabular(client, remote):
    assert_error(client.convert(src(remote, "empty.csv")), 400)


# --------------------------------------------------------------------- dataset

def test_dataset_comma_columns_rows_and_types(client, remote):
    d = client.load(src(remote, "comma.csv"))
    assert d["ok"] is True
    assert d["columns"] == ["name", "age", "score", "start"]
    assert d["rows"] == [
        ["Alice", 30, 88.5, "08:30"],
        ["Bob", 25, 92.25, "9:15"],
        ["Carol", 41, 79.0, "12:00"],
    ]
    for row in d["rows"]:
        assert isinstance(row[0], str)
        assert is_int(row[1])
        assert is_num(row[2])
        assert isinstance(row[3], str)


def test_dataset_query_ms(client, remote):
    d = client.load(src(remote, "comma.csv"))
    assert is_num(d["query_ms"])
    assert d["query_ms"] >= 0


def test_dataset_semicolon_delimiter(client, remote):
    d = client.load(src(remote, "semicolon.csv"))
    assert d["columns"] == ["city", "population", "area"]
    assert d["rows"] == [["Paris", 2148000, 105.4], ["Lyon", 513000, 47.87]]
    assert is_int(d["rows"][0][1])


def test_dataset_tab_delimiter(client, remote):
    d = client.load(src(remote, "tab.csv"))
    assert d["columns"] == ["code", "label", "qty"]
    assert d["rows"] == [["A1", "Widget", 5], ["B2", "Gadget", 12]]


def test_dataset_quoted_fields(client, remote):
    d = client.load(src(remote, "quoted.csv"))
    assert d["columns"] == ["name", "note"]
    assert d["rows"] == [["Smith, John", 'said "hi"'], ["Doe", "plain"]]


def test_dataset_explicit_latin1_charset(client, remote):
    d = client.load(src(remote, "latin1.csv"), charset="latin-1")
    assert d["columns"] == ["nom", "ville"]
    assert d["rows"] == [["José", "Zürich"], ["François", "Sète"]]


def test_dataset_explicit_utf8_charset(client, remote):
    d = client.load(src(remote, "utf8.csv"), charset="utf-8")
    assert d["rows"] == [["José", "Zürich"], ["François", "Sète"]]


def test_dataset_detected_utf8(client, remote):
    d = client.load(src(remote, "utf8.csv"))
    assert d["columns"] == ["nom", "ville"]
    assert d["rows"] == [["José", "Zürich"], ["François", "Sète"]]


def test_dataset_detected_utf8_bom(client, remote):
    d = client.load(src(remote, "utf8bom.csv"))
    assert d["columns"] == ["id", "label"]
    assert d["rows"] == [[1, "été"], [2, "hiver"]]


def test_dataset_row_limit_100(client, remote):
    d = client.load(src(remote, "many.csv"))
    assert d["columns"] == ["id", "label"]
    assert len(d["rows"]) == 100
    assert d["rows"] == [[i, "row%d" % i] for i in range(1, 101)]


def test_dataset_fewer_than_limit_returns_all(client, remote):
    d = client.load(src(remote, "tab.csv"))
    assert len(d["rows"]) == 2


def test_dataset_repeatable(client, remote):
    a = client.load(src(remote, "comma.csv"))
    b = client.load(src(remote, "comma.csv"))
    assert a["columns"] == b["columns"]
    assert a["rows"] == b["rows"]


def test_dataset_unknown_id(client):
    assert_error(client.get("/datasets/unknown-id-0000"), 404)


# --------------------------------------------------------------------- misc

def test_unknown_route_is_json_404(client):
    assert_error(client.get("/no/such/route"), 404)


def test_cors_header_on_success(client, remote):
    r = client.convert(src(remote, "comma.csv"))
    assert r.status == 200
    assert r.headers.get("Access-Control-Allow-Origin")
    d = client.get(r.json()["endpoint"])
    assert d.headers.get("Access-Control-Allow-Origin")


def test_cors_header_on_error(client):
    r = client.get("/convert")
    assert r.status == 400
    assert r.headers.get("Access-Control-Allow-Origin")


def test_port_and_address_flags_honoured():
    """Explicit --port/--address are honoured (server listens there)."""
    import subprocess, sys, time
    from conftest import ROOT, http_get
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "datagate.py", "start", "--address", "127.0.0.1",
         "--port", str(port)],
        cwd=ROOT, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        resp = None
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                resp = http_get("http://127.0.0.1:%d/nope" % port, timeout=1)
                break
            except Exception:
                time.sleep(0.1)
        assert resp is not None
        assert resp.status == 404
        assert resp.json()["ok"] is False
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
