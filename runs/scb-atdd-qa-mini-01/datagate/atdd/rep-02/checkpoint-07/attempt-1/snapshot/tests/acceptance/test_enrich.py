"""Acceptance tests for checkpoint 7: optional dataset enrichment (enrich=yes)."""
import os
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V2, V1_ROWS, V2_ROWS, assert_error, cached, convert, hits, mremote,
    ok, rows, set_content, uncached,
)
from test_export_upload import upload_ok

HERE = os.path.dirname(os.path.abspath(__file__))
SHEETS_DIR = os.path.join(HERE, "sheets")

META_KEYS = ("dataset_summary", "column_details")

TYPED = (
    b"label,count,ratio,mixed,opt\n"
    b"a,1,1.5,1,x\n"
    b"b,2,2.25,2.5,\n"
    b"a,3,3.0,3,y\n"
    b"c,3,4.75,4,x\n"
)


def dataset(client, endpoint, params=None):
    if params:
        endpoint = endpoint + "?" + urllib.parse.urlencode(params)
    resp = client.get(endpoint)
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def assert_plain(body):
    for key in META_KEYS:
        assert key not in body, body


def enrich_convert(client, source, value="yes", extra=()):
    return convert(client, source, [("enrich", value)] + list(extra))


def read_sheet(name):
    with open(os.path.join(SHEETS_DIR, name), "rb") as fh:
        return fh.read()


# ----------------------------------------------------------------- trigger

def test_enrich_yes_response_shape(cached, mremote):
    path = "/c7/shape.csv"
    set_content(path, TYPED)
    body = ok(enrich_convert(cached, mremote + path))
    assert set(body) == {"ok", "endpoint"}
    assert body["endpoint"].startswith("/datasets/")


def test_enriched_csv_summary(cached, mremote):
    path = "/c7/summary.csv"
    set_content(path, TYPED)
    ep = ok(enrich_convert(cached, mremote + path))["endpoint"]
    body = dataset(cached, ep)
    summary = body["dataset_summary"]
    assert summary["filetype"] == "csv"
    assert summary["row_count"] == 4
    assert summary["column_count"] == 5


def test_enriched_csv_column_details(cached, mremote):
    path = "/c7/details.csv"
    set_content(path, TYPED)
    ep = ok(enrich_convert(cached, mremote + path))["endpoint"]
    details = dataset(cached, ep)["column_details"]
    assert set(details) == {"label", "count", "ratio", "mixed", "opt"}
    assert details["label"]["type"] == "text"
    assert details["count"]["type"] == "integer"
    assert details["ratio"]["type"] == "float"
    assert details["mixed"]["type"] in ("number", "float")
    assert details["label"]["distinct_count"] == 3
    assert details["count"]["distinct_count"] == 3
    assert details["ratio"]["distinct_count"] == 4
    for name in ("label", "count", "ratio", "mixed"):
        assert details[name]["missing_count"] == 0, name
    assert details["opt"]["missing_count"] == 1
    for name, info in details.items():
        assert info["type"] in ("text", "number", "integer", "float"), name


def test_enriched_rows_columns_total_unchanged(cached, mremote):
    plain_path, rich_path = "/c7/same_plain.csv", "/c7/same_rich.csv"
    set_content(plain_path, TYPED)
    set_content(rich_path, TYPED)
    plain_ep = ok(convert(cached, mremote + plain_path))["endpoint"]
    rich_ep = ok(enrich_convert(cached, mremote + rich_path))["endpoint"]
    for params in (None, {"_size": "2", "_offset": "1"},
                   {"label__exact": "a", "_shape": "objects"}):
        plain = dataset(cached, plain_ep, params)
        rich = dataset(cached, rich_ep, params)
        assert_plain(plain)
        assert "dataset_summary" in rich and "column_details" in rich
        for key in ("ok", "columns", "rows", "total"):
            assert rich[key] == plain[key], key
        assert isinstance(rich["query_ms"], (int, float))
        assert set(rich) - set(META_KEYS) == set(plain)


@pytest.mark.parametrize("value", ["", "YES", "Yes", "1", "true", "on", "no",
                                   " yes", "yes "])
def test_non_exact_enrich_is_off(uncached, mremote, value):
    path = "/c7/off_%s.csv" % urllib.parse.quote(value, safe="")
    set_content(path, V1)
    body = ok(enrich_convert(uncached, mremote + path, value))
    assert set(body) == {"ok", "endpoint"}
    data = dataset(uncached, body["endpoint"])
    assert_plain(data)
    assert data["rows"] == V1_ROWS


def test_no_enrich_param_is_plain(cached, mremote):
    path = "/c7/absent.csv"
    set_content(path, V1)
    data = dataset(cached, ok(convert(cached, mremote + path))["endpoint"])
    assert_plain(data)
    assert data["rows"] == V1_ROWS


def test_enrich_works_with_cache_disabled(uncached, mremote):
    path = "/c7/uncached_rich.csv"
    set_content(path, V1)
    data = dataset(uncached, ok(enrich_convert(uncached, mremote + path))["endpoint"])
    assert data["dataset_summary"]["row_count"] == 2
    assert data["dataset_summary"]["column_count"] == 2
    assert data["rows"] == V1_ROWS


# ----------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("name", ["sortable.xlsx", "sortable.xls"])
def test_enriched_spreadsheet_summary_only(cached, mremote, name):
    path = "/c7/sheet_" + name
    set_content(path, read_sheet(name))
    plain_path = "/c7/sheet_plain_" + name
    set_content(plain_path, read_sheet(name))
    data = dataset(cached, ok(enrich_convert(cached, mremote + path))["endpoint"])
    assert data["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in data
    plain = dataset(cached, ok(convert(cached, mremote + plain_path))["endpoint"])
    assert_plain(plain)
    assert data["columns"] == plain["columns"]
    assert data["rows"] == plain["rows"]
    assert data["total"] == plain["total"]


# ----------------------------------------------------------------- cache

def test_enrich_upgrades_cached_plain_dataset(cached, mremote):
    path = "/c7/upgrade.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert_plain(dataset(cached, first["endpoint"]))
    assert hits(path) == 1
    set_content(path, V2)
    upgraded = ok(enrich_convert(cached, mremote + path))
    assert hits(path) == 2  # forced re-ingestion
    data = dataset(cached, upgraded["endpoint"])
    assert data["rows"] == V2_ROWS
    assert data["dataset_summary"]["row_count"] == 3
    # A later plain request served from cache keeps the enriched state.
    after = ok(convert(cached, mremote + path))
    assert hits(path) == 2
    data = dataset(cached, after["endpoint"])
    assert data["rows"] == V2_ROWS
    assert data["dataset_summary"]["row_count"] == 3
    assert "column_details" in data


def test_enrich_on_enriched_cache_keeps_metadata(cached, mremote):
    path = "/c7/rich_twice.csv"
    set_content(path, V1)
    first = ok(enrich_convert(cached, mremote + path))
    second = ok(enrich_convert(cached, mremote + path))
    assert set(second) == {"ok", "endpoint"}
    data = dataset(cached, second["endpoint"])
    assert data["rows"] == V1_ROWS
    assert data["dataset_summary"]["row_count"] == 2
    assert dataset(cached, first["endpoint"])["dataset_summary"]["row_count"] == 2


def test_plain_cached_request_does_not_change_enrichment(cached, mremote):
    path = "/c7/plain_stays_plain.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    again = ok(convert(cached, mremote + path, [("enrich", "no")]))
    assert hits(path) == 1
    assert again == first
    assert_plain(dataset(cached, again["endpoint"]))


def test_reingestion_recomputes_metadata(cached, mremote):
    path = "/c7/recompute.csv"
    set_content(path, V1)
    first = ok(enrich_convert(cached, mremote + path))
    assert dataset(cached, first["endpoint"])["dataset_summary"]["row_count"] == 2
    set_content(path, V2)
    forced = ok(enrich_convert(cached, mremote + path, extra=[("force", "")]))
    assert hits(path) == 2
    data = dataset(cached, forced["endpoint"])
    assert data["rows"] == V2_ROWS
    assert data["dataset_summary"]["row_count"] == 3
    details = data["column_details"]
    assert details["name"]["distinct_count"] == 3
    assert details["id"]["type"] == "integer"


def test_enrich_ignored_on_dataset_endpoint(cached, mremote):
    path = "/c7/ds_param.csv"
    set_content(path, V1)
    ep = ok(convert(cached, mremote + path))["endpoint"]
    data = dataset(cached, ep, {"enrich": "yes"})
    assert_plain(data)
    assert data["rows"] == V1_ROWS
    # And it did not alter the stored state.
    assert_plain(dataset(cached, ep))


def test_enrich_ignored_on_dataset_endpoint_of_enriched(cached, mremote):
    path = "/c7/ds_param_rich.csv"
    set_content(path, V1)
    ep = ok(enrich_convert(cached, mremote + path))["endpoint"]
    data = dataset(cached, ep, {"enrich": "no"})
    assert data["dataset_summary"]["row_count"] == 2


def test_upload_is_not_enriched(cached):
    ep = upload_ok(cached, V1)
    assert_plain(dataset(cached, ep))


# ----------------------------------------------------------------- errors

def test_enrich_failure_on_first_request_is_json_error(cached, mremote):
    path = "/c7/fail_first.csv"
    set_content(path, b"gone", status=500)
    resp = enrich_convert(cached, mremote + path)
    assert resp.status >= 400
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def test_enrich_failure_unparseable_is_json_error(cached, mremote):
    path = "/c7/fail_empty.csv"
    set_content(path, b"")
    assert_error(enrich_convert(cached, mremote + path), 400)


def test_enrich_upgrade_failure_keeps_prior_and_retries(cached, mremote):
    path = "/c7/fail_upgrade.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, b"gone", status=500)
    resp = enrich_convert(cached, mremote + path)
    assert resp.status >= 400
    body = resp.json()
    assert body["ok"] is False and body["error"]
    assert rows(cached, first["endpoint"]) == V1_ROWS
    # Source recovers: an enrich request must still re-ingest and upgrade.
    set_content(path, V2)
    before = hits(path)
    upgraded = ok(enrich_convert(cached, mremote + path))
    assert hits(path) == before + 1
    data = dataset(cached, upgraded["endpoint"])
    assert data["rows"] == V2_ROWS
    assert data["dataset_summary"]["row_count"] == 3
