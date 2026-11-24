"""Checkpoint: optional dataset enrichment via /convert?enrich=yes."""
import pytest

from _make_spreadsheets import make_xls, make_xlsx
from test_cache import MutableSource, assert_error, q, server_factory  # noqa: F401

# Column types: name=text, qty=integer, price=float, score=number (mixed
# int/float), note=text with missing values.
TYPED = (
    b"name,qty,price,score,note\n"
    b"alpha,1,1.5,1,x\n"
    b"beta,2,2.25,2.5,\n"
    b"alpha,3,3.5,3,y\n"
    b"gamma,1,4.75,4.5,\n"
)
SIMPLE_V1 = b"name,value\nalpha,1\nbeta,2\n"
SIMPLE_V2 = b"name,value,extra\ngamma,3,a\ndelta,4,b\nepsilon,5,c\n"

SHEETS = [("Sheet1", [["a", "b"], ["x", "1"], ["y", "2"]])]


@pytest.fixture(scope="module")
def source():
    s = MutableSource()
    yield s
    s.close()


@pytest.fixture
def dg(server_factory):  # noqa: F811
    return server_factory(None)


def convert(client, url, extra=""):
    return client.get("/convert?" + q(url, extra))


def fetch_dataset(client, endpoint, params=None):
    status, _, body = client.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


def ok_endpoint(status, body):
    assert status == 200, body
    assert body == {"ok": True, "endpoint": body["endpoint"]}
    assert body["endpoint"].startswith("/datasets/")
    return body["endpoint"]


def assert_not_enriched(data):
    assert "dataset_summary" not in data, data
    assert "column_details" not in data, data


# ------------------------------------------------------------ CSV metadata

def test_enriched_csv_summary_and_details(dg, source):
    _, url = source.new_url(TYPED)
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    data = fetch_dataset(dg, ep)
    summary = data["dataset_summary"]
    assert summary["filetype"] == "csv"
    assert summary["row_count"] == 4
    assert summary["column_count"] == 5
    details = data["column_details"]
    assert set(details) == {"name", "qty", "price", "score", "note"}
    assert details["name"]["type"] == "text"
    assert details["name"]["distinct_count"] == 3
    assert details["name"]["missing_count"] == 0
    assert details["qty"]["type"] == "integer"
    assert details["qty"]["distinct_count"] == 3
    assert details["qty"]["missing_count"] == 0
    assert details["price"]["type"] == "float"
    assert details["price"]["distinct_count"] == 4
    assert details["price"]["missing_count"] == 0
    assert details["note"]["type"] == "text"
    assert details["note"]["missing_count"] == 2


def test_enriched_csv_mixed_numeric_column_is_number(dg, source):
    _, url = source.new_url(TYPED)
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    details = fetch_dataset(dg, ep)["column_details"]
    assert details["score"]["type"] == "number"
    assert details["score"]["distinct_count"] == 4
    assert details["score"]["missing_count"] == 0


def test_enriched_does_not_change_standard_fields(dg, source):
    _, url_plain = source.new_url(TYPED)
    _, url_rich = source.new_url(TYPED)
    ep_plain = ok_endpoint(*convert(dg, url_plain)[::2])
    ep_rich = ok_endpoint(*convert(dg, url_rich, "enrich=yes")[::2])
    plain = fetch_dataset(dg, ep_plain)
    rich = fetch_dataset(dg, ep_rich)
    assert_not_enriched(plain)
    for key in ("ok", "columns", "rows", "total"):
        assert rich[key] == plain[key]
    assert isinstance(rich["query_ms"], (int, float))
    assert set(rich) - set(plain) == {"dataset_summary", "column_details"}


def test_enriched_metadata_is_dataset_level_with_paging(dg, source):
    _, url = source.new_url(TYPED)
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    data = fetch_dataset(dg, ep, {"_size": "1", "_shape": "objects"})
    assert len(data["rows"]) == 1
    assert data["total"] == 4
    assert data["dataset_summary"]["row_count"] == 4
    assert data["dataset_summary"]["column_count"] == 5
    assert "qty" in data["column_details"]


def test_non_enriched_omits_metadata(dg, source):
    _, url = source.new_url(TYPED)
    ep = ok_endpoint(*convert(dg, url)[::2])
    assert_not_enriched(fetch_dataset(dg, ep))


@pytest.mark.parametrize("extra", ["enrich=YES", "enrich=Yes", "enrich=true",
                                   "enrich=1", "enrich=no", "enrich=",
                                   "enrich", "enrich=yes%20"])
def test_only_exact_yes_enables(dg, source, extra):
    _, url = source.new_url(TYPED)
    ep = ok_endpoint(*convert(dg, url, extra)[::2])
    data = fetch_dataset(dg, ep)
    assert_not_enriched(data)
    assert data["total"] == 4


# ------------------------------------------------------------ spreadsheets

@pytest.mark.parametrize("maker", [make_xlsx, make_xls], ids=["xlsx", "xls"])
def test_enriched_spreadsheet_summary_only(dg, source, maker):
    _, url = source.new_url(maker(SHEETS))
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    data = fetch_dataset(dg, ep)
    assert data["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in data
    assert data["columns"] == ["a", "b"]
    assert len(data["rows"]) == 2


@pytest.mark.parametrize("maker", [make_xlsx, make_xls], ids=["xlsx", "xls"])
def test_non_enriched_spreadsheet_omits_metadata(dg, source, maker):
    _, url = source.new_url(maker(SHEETS))
    ep = ok_endpoint(*convert(dg, url)[::2])
    assert_not_enriched(fetch_dataset(dg, ep))


# ------------------------------------------------------------ cache

def test_enrich_on_cached_plain_dataset_reingests(dg, source):
    path, url = source.new_url(SIMPLE_V1)
    ep = ok_endpoint(*convert(dg, url)[::2])
    assert source.count(path) == 1
    source.set(path, SIMPLE_V2)
    ep2 = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    assert ep2 == ep
    assert source.count(path) == 2
    data = fetch_dataset(dg, ep)
    assert data["columns"] == ["name", "value", "extra"]
    assert data["total"] == 3
    assert data["dataset_summary"]["row_count"] == 3
    assert data["dataset_summary"]["column_count"] == 3
    assert data["column_details"]["value"]["type"] == "integer"


def test_plain_convert_on_enriched_cache_keeps_enrichment(dg, source):
    path, url = source.new_url(SIMPLE_V1)
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    hits = source.count(path)
    source.set(path, SIMPLE_V2)
    assert ok_endpoint(*convert(dg, url)[::2]) == ep
    assert source.count(path) == hits
    data = fetch_dataset(dg, ep)
    assert data["dataset_summary"]["row_count"] == 2
    assert data["rows"] == [["alpha", 1], ["beta", 2]]


def test_enrich_on_enriched_cache_succeeds(dg, source):
    _, url = source.new_url(SIMPLE_V1)
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    assert ok_endpoint(*convert(dg, url, "enrich=yes")[::2]) == ep
    data = fetch_dataset(dg, ep)
    assert data["dataset_summary"]["row_count"] == 2
    assert data["column_details"]["name"]["distinct_count"] == 2


def test_forced_enrich_recomputes_from_current_bytes(dg, source):
    path, url = source.new_url(SIMPLE_V1)
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    source.set(path, SIMPLE_V2)
    ok_endpoint(*convert(dg, url, "force&enrich=yes")[::2])
    data = fetch_dataset(dg, ep)
    assert data["total"] == 3
    assert data["dataset_summary"]["row_count"] == 3
    assert data["dataset_summary"]["column_count"] == 3
    assert set(data["column_details"]) == {"name", "value", "extra"}
    assert data["column_details"]["name"]["distinct_count"] == 3


def test_cache_disabled_enrich_works(server_factory, source):  # noqa: F811
    client = server_factory("false")
    path, url = source.new_url(SIMPLE_V1)
    ep = ok_endpoint(*convert(client, url, "enrich=yes")[::2])
    data = fetch_dataset(client, ep)
    assert data["dataset_summary"]["row_count"] == 2
    source.set(path, SIMPLE_V2)
    ok_endpoint(*convert(client, url, "enrich=yes")[::2])
    data = fetch_dataset(client, ep)
    assert data["dataset_summary"]["row_count"] == 3


# ------------------------------------------------------------ errors

def test_enrich_remote_error_returns_json_error(dg, source):
    _, url = source.new_url(b"boom", status=500)
    s, _, b = convert(dg, url, "enrich=yes")
    assert_error(s, b, 404)


def test_enrich_non_tabular_returns_json_error(dg, source):
    _, url = source.new_url(b"name,value\n")
    s, _, b = convert(dg, url, "enrich=yes")
    assert_error(s, b, 400)


def test_failed_forced_enrich_keeps_prior_enriched_dataset(dg, source):
    path, url = source.new_url(SIMPLE_V1)
    ep = ok_endpoint(*convert(dg, url, "enrich=yes")[::2])
    source.set(path, b"boom", status=500)
    s, _, b = convert(dg, url, "force&enrich=yes")
    assert_error(s, b, 404)
    data = fetch_dataset(dg, ep)
    assert data["rows"] == [["alpha", 1], ["beta", 2]]
    assert data["dataset_summary"]["row_count"] == 2
    assert "column_details" in data


def test_failed_enrich_upgrade_keeps_prior_plain_dataset(dg, source):
    path, url = source.new_url(SIMPLE_V1)
    ep = ok_endpoint(*convert(dg, url)[::2])
    source.set(path, b"name,value\n")
    s, _, b = convert(dg, url, "enrich=yes")
    assert_error(s, b, 400)
    data = fetch_dataset(dg, ep)
    assert data["rows"] == [["alpha", 1], ["beta", 2]]
