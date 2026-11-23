"""Acceptance tests for checkpoint 7: optional dataset enrichment (enrich=yes).

Uses only the public interface: ``python datagate.py start`` and HTTP.
"""

import urllib.parse

import pytest

import spreadsheets
from conftest import http_get
from test_cache import convert_raw, ingest, launch, mutable  # noqa: F401
from test_datagate import assert_error
from test_export_upload import http_post, multipart

ENRICH_CSV = (
    b"name,qty,price,mixed,note\n"
    b"Alice,3,1.5,1,x\n"
    b"Bob,3,2.25,2.5,\n"
    b"Alice,7,1.5,3,y\n"
    b"Dan,10,4.0,4.5,\n"
)
V1 = b"name,score\nAlice,1\nBob,2\n"
V2 = b"name,score\nCarol,3\nDan,4\nEve,5\n"
BOOK = spreadsheets.build_xlsx([("S", [["a", "b"], ["x", 1], ["y", 2]])])
BOOK_XLS = spreadsheets.build_xls([("S", [["a", "b"], ["x", 1], ["y", 2]])])

META_KEYS = ("dataset_summary", "column_details")


def query(base, endpoint, suffix=""):
    resp = http_get(base + endpoint + (("?" + suffix) if suffix else ""))
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    return body


def assert_not_enriched(body):
    for key in META_KEYS:
        assert key not in body, body


def assert_csv_filetype(summary):
    assert isinstance(summary["filetype"], str)
    assert "csv" in summary["filetype"].lower()


# --------------------------------------------------------------------------
# Enriched CSV output
# --------------------------------------------------------------------------

def test_enrich_yes_convert_response_shape(launch, mutable):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    resp = convert_raw(dg.base, mutable.base + "/e.csv", "enrich=yes")
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    assert body["endpoint"].startswith("/datasets/")
    assert set(body) == {"ok", "endpoint"}


def test_enriched_csv_summary(launch, mutable):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    ep = ingest(dg.base, mutable.base + "/e.csv", "enrich=yes")
    body = query(dg.base, ep)
    s = body["dataset_summary"]
    assert_csv_filetype(s)
    assert s["row_count"] == 4
    assert s["column_count"] == 5


def test_enriched_csv_column_details(launch, mutable):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    ep = ingest(dg.base, mutable.base + "/e.csv", "enrich=yes")
    d = query(dg.base, ep)["column_details"]
    assert set(d) == {"name", "qty", "price", "mixed", "note"}
    for col in d.values():
        assert col["type"] in ("text", "number", "integer", "float")
    assert d["name"]["type"] == "text"
    assert d["name"]["distinct_count"] == 3
    assert d["name"]["missing_count"] == 0
    assert d["qty"]["type"] in ("integer", "number")
    assert d["qty"]["distinct_count"] == 3
    assert d["qty"]["missing_count"] == 0
    assert d["price"]["type"] in ("float", "number")
    assert d["price"]["distinct_count"] == 3
    assert d["price"]["missing_count"] == 0
    assert d["mixed"]["type"] in ("float", "number")
    assert d["mixed"]["distinct_count"] == 4
    assert d["note"]["type"] == "text"
    assert d["note"]["missing_count"] == 2
    # Two distinct non-missing values; implementations may count "missing".
    assert d["note"]["distinct_count"] in (2, 3)


def test_enriched_rows_columns_total_unchanged(launch, mutable):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    plain = query(dg.base, ingest(dg.base, mutable.base + "/e.csv?v=plain"))
    rich = query(dg.base, ingest(dg.base, mutable.base + "/e.csv?v=rich", "enrich=yes"))
    for key in ("ok", "columns", "rows", "total"):
        assert rich[key] == plain[key]
    assert isinstance(rich["query_ms"], (int, float)) and rich["query_ms"] >= 0
    assert set(rich) - set(plain) == {"dataset_summary", "column_details"}


def test_enriched_metadata_independent_of_controls(launch, mutable):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    ep = ingest(dg.base, mutable.base + "/e.csv", "enrich=yes")
    body = query(dg.base, ep, "_size=1&_offset=1")
    assert len(body["rows"]) == 1
    assert body["dataset_summary"]["row_count"] == 4
    assert body["column_details"]["name"]["distinct_count"] == 3


# --------------------------------------------------------------------------
# Trigger: only exact enrich=yes
# --------------------------------------------------------------------------

def test_no_enrich_param_omits_metadata(launch, mutable):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    assert_not_enriched(query(dg.base, ingest(dg.base, mutable.base + "/e.csv")))


@pytest.mark.parametrize("value", [
    "no", "YES", "Yes", "true", "1", "on", "", "yes ", " yes", "y", "yess",
])
def test_non_exact_enrich_values_keep_enrichment_off(launch, mutable, value):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    suffix = "enrich=" + urllib.parse.quote(value)
    resp = convert_raw(dg.base, mutable.base + "/e.csv", suffix)
    if resp.status == 200:
        body = resp.json()
        assert body["ok"] is True
        assert_not_enriched(query(dg.base, body["endpoint"]))
    else:
        assert_error(resp, resp.status)


def test_enrich_flag_without_value_keeps_enrichment_off(launch, mutable):
    dg = launch()
    mutable.set("/e.csv", ENRICH_CSV)
    ep = ingest(dg.base, mutable.base + "/e.csv", "enrich")
    assert_not_enriched(query(dg.base, ep))


# --------------------------------------------------------------------------
# Spreadsheets
# --------------------------------------------------------------------------

@pytest.mark.parametrize("name,data", [("/b.xlsx", BOOK), ("/b.xls", BOOK_XLS)])
def test_enriched_spreadsheet_has_only_summary(launch, mutable, name, data):
    dg = launch()
    mutable.set(name, data)
    ep = ingest(dg.base, mutable.base + name, "enrich=yes")
    body = query(dg.base, ep)
    assert body["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in body
    assert body["columns"] == ["a", "b"]
    assert body["rows"] == [["x", 1], ["y", 2]]


@pytest.mark.parametrize("name,data", [("/b.xlsx", BOOK), ("/b.xls", BOOK_XLS)])
def test_non_enriched_spreadsheet_omits_metadata(launch, mutable, name, data):
    dg = launch()
    mutable.set(name, data)
    assert_not_enriched(query(dg.base, ingest(dg.base, mutable.base + name)))


# --------------------------------------------------------------------------
# Cache interaction
# --------------------------------------------------------------------------

def test_enrich_on_cached_plain_dataset_reingests(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep1 = ingest(dg.base, src)
    assert_not_enriched(query(dg.base, ep1))
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src, "enrich=yes")
    assert ep2 == ep1
    body = query(dg.base, ep2)
    assert body["rows"] == [["Carol", 3], ["Dan", 4], ["Eve", 5]]
    assert body["dataset_summary"]["row_count"] == 3
    assert body["column_details"]["name"]["distinct_count"] == 3
    assert mutable.hit_count("/d.csv") == 2


def test_upgraded_state_persists_for_plain_cached_convert(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ingest(dg.base, src)
    ep = ingest(dg.base, src, "enrich=yes")
    hits = mutable.hit_count("/d.csv")
    # Plain cached convert: no re-ingestion, enrichment state unchanged.
    assert ingest(dg.base, src) == ep
    assert mutable.hit_count("/d.csv") == hits
    body = query(dg.base, ep)
    assert body["dataset_summary"]["row_count"] == 2
    assert "column_details" in body


def test_enrich_on_cached_enriched_dataset_keeps_metadata(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep1 = ingest(dg.base, src, "enrich=yes")
    ep2 = ingest(dg.base, src, "enrich=yes")
    assert ep2 == ep1
    body = query(dg.base, ep1)
    assert body["dataset_summary"]["row_count"] == 2
    assert body["rows"] == [["Alice", 1], ["Bob", 2]]


def test_forced_enriched_reingest_recomputes_metadata(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src, "enrich=yes")
    assert query(dg.base, ep)["dataset_summary"]["row_count"] == 2
    mutable.set("/d.csv", V2)
    # Checkpoint 7 QA round 2: a forced refresh keeps the endpoint and
    # recomputes metadata behind it (round-1 change reverted).
    ep2 = ingest(dg.base, src, "enrich=yes&force")
    # Checkpoint 7 QA round 3: refreshed endpoint; original refreshed too.
    assert ep2 != ep
    assert query(dg.base, ep)["dataset_summary"]["row_count"] == 3
    body = query(dg.base, ep2)
    assert body["rows"] == [["Carol", 3], ["Dan", 4], ["Eve", 5]]
    assert body["dataset_summary"]["row_count"] == 3
    assert body["column_details"]["name"]["distinct_count"] == 3


def test_enrich_with_cache_disabled(launch, mutable):
    dg = launch(cache_enabled="0")
    mutable.set("/d.csv", V1)
    ep = ingest(dg.base, mutable.base + "/d.csv", "enrich=yes")
    body = query(dg.base, ep)
    assert body["dataset_summary"]["row_count"] == 2
    assert body["column_details"]["score"]["type"] in ("integer", "number")


# --------------------------------------------------------------------------
# enrich applies only on /convert
# --------------------------------------------------------------------------

def test_enrich_param_on_dataset_query_is_ignored(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    ep = ingest(dg.base, mutable.base + "/d.csv")
    resp = http_get(dg.base + ep + "?enrich=yes")
    if resp.status == 200:
        assert_not_enriched(resp.json())
    else:
        assert_error(resp, resp.status)
    assert_not_enriched(query(dg.base, ep))


def test_enrich_param_on_dataset_query_does_not_strip_metadata(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    ep = ingest(dg.base, mutable.base + "/d.csv", "enrich=yes")
    resp = http_get(dg.base + ep + "?enrich=no")
    if resp.status == 200:
        assert "dataset_summary" in resp.json()
    assert "dataset_summary" in query(dg.base, ep)


def test_enrich_param_on_upload_is_ignored(launch):
    dg = launch()
    body, ctype = multipart([("file", "up.csv", b"k,v\nenrichup,1\n")])
    resp = http_post(dg.base + "/upload?enrich=yes", body, ctype)
    assert resp.status == 200, resp.raw
    ep = resp.json()["endpoint"]
    assert_not_enriched(query(dg.base, ep))


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

def test_enrich_with_missing_source_is_json_error(launch, mutable):
    dg = launch()
    assert_error(convert_raw(dg.base, mutable.base + "/missing.csv", "enrich=yes"), 404)


def test_enrich_upgrade_failure_returns_error_not_plain(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src)
    mutable.set("/d.csv", b"boom", status=500)
    resp = convert_raw(dg.base, src, "enrich=yes")
    assert resp.status >= 400, resp.raw
    assert_error(resp, resp.status)
    # Stored data stays usable and was not marked enriched.
    body = query(dg.base, ep)
    assert body["rows"] == [["Alice", 1], ["Bob", 2]]
    assert_not_enriched(body)


def test_enrich_non_tabular_source_is_json_error(launch, mutable):
    dg = launch()
    mutable.set("/bad.csv", b"\x00\x01\x02binary\x00")
    assert_error(convert_raw(dg.base, mutable.base + "/bad.csv", "enrich=yes"), 400)
