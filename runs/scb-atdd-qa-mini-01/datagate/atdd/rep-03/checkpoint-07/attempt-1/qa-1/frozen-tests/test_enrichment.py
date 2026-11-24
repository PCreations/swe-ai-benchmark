"""Acceptance tests for optional dataset enrichment (`/convert?...&enrich=yes`)."""
import pytest

from conftest import DATA_DIR
from test_cache import (  # noqa: F401
    HEADER_ONLY, gate_default, gate_off, ok_endpoint, source,
)
from test_datagate import assert_error
from test_export_upload import BOUNDARY, http_request, multipart_body

ENRICH_CSV = (
    b"name,qty,price,note\n"
    b"apple,1,0.5,x\n"
    b"banana,2,1.25,\n"
    b"apple,3,2.5,y\n"
)
ENRICH_ROWS = [["apple", 1, 0.5, "x"], ["banana", 2, 1.25, ""], ["apple", 3, 2.5, "y"]]
ENRICH_CSV_V2 = (
    b"name,qty\n"
    b"a,1\n"
    b"b,2\n"
    b"c,3\n"
    b"d,4\n"
    b"e,5\n"
)

TYPE_LABELS = {"text", "number", "integer", "float"}


def query(gate, endpoint, extra=""):
    r = gate.get(endpoint + (("?" + extra) if extra else ""))
    assert r.status == 200, r.body
    body = r.json()
    assert body["ok"] is True
    return body


def assert_not_enriched(body):
    assert "dataset_summary" not in body, body
    assert "column_details" not in body, body


def assert_enriched_csv(body, row_count, columns):
    summary = body["dataset_summary"]
    assert summary["filetype"] == "csv"
    assert summary["row_count"] == row_count
    assert summary["column_count"] == len(columns)
    details = body["column_details"]
    assert set(details) == set(columns)
    for col in columns:
        d = details[col]
        assert d["type"] in TYPE_LABELS
        assert isinstance(d["distinct_count"], int)
        assert isinstance(d["missing_count"], int)
    return details


def convert(gate, url, extra=""):
    return gate.convert(url, extra)


# ---------------------------------------------------------------- trigger

def test_enrich_yes_success_response_shape(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    r = convert(gate_default, source.url(path), "enrich=yes")
    assert r.status == 200, r.body
    data = r.json()
    assert set(data) == {"ok", "endpoint"}
    assert data["ok"] is True
    assert data["endpoint"].startswith("/datasets/")


def test_enriched_csv_metadata(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    ep = ok_endpoint(convert(gate_default, source.url(path), "enrich=yes"))
    body = query(gate_default, ep)
    details = assert_enriched_csv(body, 3, ["name", "qty", "price", "note"])
    assert details["name"]["type"] == "text"
    assert details["name"]["distinct_count"] == 2
    assert details["name"]["missing_count"] == 0
    assert details["qty"]["type"] in ("integer", "number")
    assert details["qty"]["distinct_count"] == 3
    assert details["qty"]["missing_count"] == 0
    assert details["price"]["type"] in ("float", "number")
    assert details["price"]["distinct_count"] == 3
    assert details["price"]["missing_count"] == 0
    assert details["note"]["type"] == "text"
    assert details["note"]["missing_count"] == 1
    # Whether the missing value counts as a distinct value is unspecified.
    assert details["note"]["distinct_count"] in (2, 3)


def test_enriched_rows_and_columns_unchanged(gate_default, source):
    p_plain = source.new_path(body=ENRICH_CSV)
    p_enr = source.new_path(body=ENRICH_CSV)
    plain = query(gate_default, ok_endpoint(convert(gate_default, source.url(p_plain))))
    enr = query(gate_default, ok_endpoint(convert(gate_default, source.url(p_enr), "enrich=yes")))
    assert enr["columns"] == plain["columns"] == ["name", "qty", "price", "note"]
    assert enr["rows"] == plain["rows"]
    assert enr["total"] == plain["total"] == 3
    assert enr["ok"] is True
    assert type(enr["query_ms"]) in (int, float) and enr["query_ms"] >= 0
    assert_not_enriched(plain)
    stripped = {k: v for k, v in enr.items()
                if k not in ("dataset_summary", "column_details", "query_ms")}
    assert stripped == {k: v for k, v in plain.items() if k != "query_ms"}


def test_enriched_summary_is_whole_dataset_under_paging(gate_default, source):
    path = source.new_path(body=ENRICH_CSV_V2)
    ep = ok_endpoint(convert(gate_default, source.url(path), "enrich=yes"))
    body = query(gate_default, ep, "_size=2&_offset=1&_shape=objects")
    assert len(body["rows"]) == 2
    assert body["total"] == 5
    assert_enriched_csv(body, 5, ["name", "qty"])


@pytest.mark.parametrize("extra", [
    "", "enrich", "enrich=", "enrich=no", "enrich=YES", "enrich=Yes",
    "enrich=true", "enrich=1", "enrich=on", "enrich=%20yes", "enrich=yes%20",
])
def test_non_exact_enrich_values_keep_enrichment_off(gate_default, source, extra):
    path = source.new_path(body=ENRICH_CSV)
    r = convert(gate_default, source.url(path), extra)
    assert r.status == 200, r.body
    data = r.json()
    assert set(data) == {"ok", "endpoint"}
    body = query(gate_default, data["endpoint"])
    assert body["rows"] == ENRICH_ROWS
    assert_not_enriched(body)


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_enriched_spreadsheet_has_only_summary(gate_default, source, name):
    p_plain = source.new_path(body=(DATA_DIR / name).read_bytes())
    p_enr = source.new_path(body=(DATA_DIR / name).read_bytes())
    plain = query(gate_default, ok_endpoint(convert(gate_default, source.url(p_plain))))
    enr = query(gate_default, ok_endpoint(convert(gate_default, source.url(p_enr), "enrich=yes")))
    assert_not_enriched(plain)
    assert enr["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in enr
    assert enr["rows"] == plain["rows"]
    assert enr["columns"] == plain["columns"]
    assert enr["total"] == plain["total"]


# ---------------------------------------------------------------- cache interplay

def test_enrich_on_cached_plain_dataset_reingests_and_upgrades(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    url = source.url(path)
    ep1 = ok_endpoint(convert(gate_default, url))
    assert source.hit_count(path) == 1
    assert_not_enriched(query(gate_default, ep1))

    source.set(path, 200, ENRICH_CSV_V2)
    ep2 = ok_endpoint(convert(gate_default, url, "enrich=yes"))
    assert source.hit_count(path) == 2
    assert ep2 == ep1
    body = query(gate_default, ep2)
    # metadata and rows recomputed from the current source bytes
    assert body["columns"] == ["name", "qty"]
    assert body["total"] == 5
    assert_enriched_csv(body, 5, ["name", "qty"])


def test_plain_request_on_enriched_cache_keeps_enrichment(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    url = source.url(path)
    ep1 = ok_endpoint(convert(gate_default, url, "enrich=yes"))
    hits = source.hit_count(path)
    ep2 = ok_endpoint(convert(gate_default, url))
    assert ep2 == ep1
    assert source.hit_count(path) == hits  # served from cache
    body = query(gate_default, ep2)
    assert_enriched_csv(body, 3, ["name", "qty", "price", "note"])


def test_enrich_on_enriched_cache_stays_enriched(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    url = source.url(path)
    ep1 = ok_endpoint(convert(gate_default, url, "enrich=yes"))
    ep2 = ok_endpoint(convert(gate_default, url, "enrich=yes"))
    assert ep2 == ep1
    assert_enriched_csv(query(gate_default, ep2), 3, ["name", "qty", "price", "note"])


def test_forced_enrich_recomputes_metadata(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    url = source.url(path)
    ep1 = ok_endpoint(convert(gate_default, url, "enrich=yes"))
    source.set(path, 200, ENRICH_CSV_V2)
    ep2 = ok_endpoint(convert(gate_default, url, "force&enrich=yes"))
    assert ep2 == ep1
    body = query(gate_default, ep2)
    assert body["rows"] == [["a", 1], ["b", 2], ["c", 3], ["d", 4], ["e", 5]]
    details = assert_enriched_csv(body, 5, ["name", "qty"])
    assert details["name"]["distinct_count"] == 5
    assert details["qty"]["missing_count"] == 0


def test_enrich_with_cache_disabled(gate_off, source):
    path = source.new_path(body=ENRICH_CSV)
    url = source.url(path)
    ep = ok_endpoint(convert(gate_off, url, "enrich=yes"))
    assert_enriched_csv(query(gate_off, ep), 3, ["name", "qty", "price", "note"])
    source.set(path, 200, ENRICH_CSV_V2)
    ep2 = ok_endpoint(convert(gate_off, url, "enrich=yes"))
    assert ep2 == ep
    assert_enriched_csv(query(gate_off, ep2), 5, ["name", "qty"])


# ---------------------------------------------------------------- scope

def test_enrich_param_on_dataset_query_has_no_effect(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    ep = ok_endpoint(convert(gate_default, source.url(path)))
    r = gate_default.get(ep + "?enrich=yes")
    assert r.status == 200, r.body
    body = r.json()
    assert body["rows"] == ENRICH_ROWS
    assert_not_enriched(body)
    # and it did not change stored state
    assert_not_enriched(query(gate_default, ep))


def test_enrich_param_on_upload_has_no_effect(gate_default):
    body = multipart_body([("file", "data.csv", ENRICH_CSV, "text/csv")])
    r = http_request(
        gate_default.base + "/upload?enrich=yes", method="POST", data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY},
    )
    ep = ok_endpoint(r)
    q = query(gate_default, ep)
    assert q["rows"] == ENRICH_ROWS
    assert_not_enriched(q)


# ---------------------------------------------------------------- errors

def test_enrich_remote_failure_is_json_error(gate_default, source):
    path = source.new_path(status=500, body=b"boom")
    assert_error(convert(gate_default, source.url(path), "enrich=yes"), 404)


def test_enrich_parse_failure_is_json_error(gate_default, source):
    path = source.new_path(body=HEADER_ONLY)
    assert_error(convert(gate_default, source.url(path), "enrich=yes"), 400)


def test_failed_enrich_upgrade_keeps_prior_plain_dataset(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    url = source.url(path)
    ep = ok_endpoint(convert(gate_default, url))
    source.set(path, 200, HEADER_ONLY)
    assert_error(convert(gate_default, url, "enrich=yes"), 400)
    body = query(gate_default, ep)
    assert body["rows"] == ENRICH_ROWS
    assert_not_enriched(body)


def test_failed_forced_enrich_keeps_prior_enriched_dataset(gate_default, source):
    path = source.new_path(body=ENRICH_CSV)
    url = source.url(path)
    ep = ok_endpoint(convert(gate_default, url, "enrich=yes"))
    source.set(path, 200, HEADER_ONLY)
    assert_error(convert(gate_default, url, "force&enrich=yes"), 400)
    body = query(gate_default, ep)
    assert body["rows"] == ENRICH_ROWS
    assert_enriched_csv(body, 3, ["name", "qty", "price", "note"])
