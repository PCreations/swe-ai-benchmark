"""Checkpoint 7: optional dataset enrichment via `/convert?...&enrich=yes`.

Every test uses its own source path on the mutable file server and its own
datagate process, so tests are independent of execution order.
"""

import pytest

from conftest import http_get
from spreadsheets import STAFF_XLS, STAFF_XLSX
from test_cache import (  # noqa: F401  (fixtures re-used)
    CONTENT, GARBAGE, V1, V2, ROWS_V1, ROWS_V2, assert_error, cached, convert,
    convert_ok, mutable_server, rows_of, start_datagate, uncached,
)

# name: text, qty: integer, price: float, code: mixed int/float,
# note: has missing values (empty cells).
MIXED = (
    b"name,qty,price,code,note\n"
    b"apple,3,1.5,1,x\n"
    b"pear,10,0.75,2.5,\n"
    b"apple,3,2.25,3,y\n"
    b"plum,7,1.5,4,x\n"
)

META_KEYS = ("dataset_summary", "column_details")


def query(base, endpoint, qs=""):
    r = http_get(base + endpoint + (("?" + qs) if qs else ""))
    assert r.status == 200, r.body
    p = r.json()
    assert p["ok"] is True
    return p


def setup(path, body=MIXED):
    CONTENT.set(path, body)


def strip_meta(payload):
    p = dict(payload)
    for k in META_KEYS:
        p.pop(k, None)
    p.pop("query_ms", None)
    return p


# ------------------------------------------------------------ trigger / shape

def test_enrich_response_shape_unchanged(cached, mutable_server):
    setup("/e_shape.csv")
    r = convert_ok(cached, mutable_server + "/e_shape.csv", "enrich=yes")
    data = r.json()
    assert set(data) == {"ok", "endpoint"}
    assert data["ok"] is True


def test_enriched_csv_dataset_summary(cached, mutable_server):
    setup("/e_summary.csv")
    ep = convert_ok(cached, mutable_server + "/e_summary.csv", "enrich=yes").json()["endpoint"]
    p = query(cached, ep)
    s = p["dataset_summary"]
    assert isinstance(s, dict)
    assert isinstance(s["filetype"], str) and s["filetype"]
    assert s["filetype"] != "excel"
    assert s["row_count"] == 4
    assert s["column_count"] == 5


def test_enriched_csv_column_details(cached, mutable_server):
    setup("/e_details.csv")
    ep = convert_ok(cached, mutable_server + "/e_details.csv", "enrich=yes").json()["endpoint"]
    d = query(cached, ep)["column_details"]
    assert set(d) == {"name", "qty", "price", "code", "note"}
    for col in d.values():
        assert col["type"] in ("text", "number", "integer", "float")
        assert isinstance(col["distinct_count"], int)
        assert isinstance(col["missing_count"], int)
    assert d["name"]["type"] == "text"
    assert d["qty"]["type"] == "integer"
    assert d["price"]["type"] == "float"
    assert d["code"]["type"] in ("number", "float")
    assert d["name"]["distinct_count"] == 3
    assert d["qty"]["distinct_count"] == 3
    assert d["price"]["distinct_count"] == 3
    assert d["code"]["distinct_count"] == 4
    for name in ("name", "qty", "price", "code"):
        assert d[name]["missing_count"] == 0
    assert d["note"]["missing_count"] == 1
    assert d["note"]["type"] == "text"


@pytest.mark.parametrize("ext,body", [("xlsx", STAFF_XLSX), ("xls", STAFF_XLS)])
def test_enriched_spreadsheet_summary_only(cached, mutable_server, ext, body):
    path = f"/e_sheet.{ext}"
    setup(path, body)
    ep = convert_ok(cached, mutable_server + path, "enrich=yes").json()["endpoint"]
    p = query(cached, ep)
    assert p["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in p


def test_non_enriched_omits_metadata(cached, mutable_server):
    setup("/e_plain.csv")
    ep = convert_ok(cached, mutable_server + "/e_plain.csv").json()["endpoint"]
    p = query(cached, ep)
    for k in META_KEYS:
        assert k not in p


@pytest.mark.parametrize("ext,body", [("xlsx", STAFF_XLSX), ("xls", STAFF_XLS)])
def test_non_enriched_spreadsheet_omits_metadata(cached, mutable_server, ext, body):
    path = f"/e_plain_sheet.{ext}"
    setup(path, body)
    ep = convert_ok(cached, mutable_server + path).json()["endpoint"]
    p = query(cached, ep)
    for k in META_KEYS:
        assert k not in p


@pytest.mark.parametrize("value", ["YES", "Yes", "true", "1", "on", "no", "", "yes "])
def test_non_exact_enrich_values_keep_enrichment_off(cached, mutable_server, value):
    slug = {"": "empty", "yes ": "yes_space"}.get(value, value)
    path = f"/e_off_{slug}.csv"
    setup(path)
    r = convert_ok(cached, mutable_server + path, "enrich=" + value.replace(" ", "%20"))
    assert set(r.json()) == {"ok", "endpoint"}
    p = query(cached, r.json()["endpoint"])
    for k in META_KEYS:
        assert k not in p


def test_bare_enrich_keeps_enrichment_off(cached, mutable_server):
    setup("/e_off_bare.csv")
    r = convert_ok(cached, mutable_server + "/e_off_bare.csv", "enrich")
    p = query(cached, r.json()["endpoint"])
    for k in META_KEYS:
        assert k not in p


def test_enrichment_does_not_change_query_fields(start_datagate, mutable_server):
    setup("/e_same_fields.csv")
    src = mutable_server + "/e_same_fields.csv"
    plain_base = start_datagate(None)
    enr_base = start_datagate(None)
    ep_plain = convert_ok(plain_base, src).json()["endpoint"]
    ep_enr = convert_ok(enr_base, src, "enrich=yes").json()["endpoint"]
    assert ep_plain == ep_enr
    for qs in ("", "_size=2&_offset=1", "_shape=objects", "_sort_desc=qty",
               "name__exact=apple", "_total=hide&_rowid=hide&_shape=objects"):
        a = query(plain_base, ep_plain, qs)
        b = query(enr_base, ep_enr, qs)
        assert "query_ms" in b
        assert strip_meta(a) == strip_meta(b), qs


def test_enriched_metadata_describes_whole_dataset(cached, mutable_server):
    setup("/e_whole.csv")
    ep = convert_ok(cached, mutable_server + "/e_whole.csv", "enrich=yes").json()["endpoint"]
    p = query(cached, ep, "_size=1&name__exact=pear")
    assert p["total"] == 1
    assert len(p["rows"]) == 1
    assert p["dataset_summary"]["row_count"] == 4


def test_enriched_export_unchanged(start_datagate, mutable_server):
    setup("/e_export.csv")
    src = mutable_server + "/e_export.csv"
    a_base = start_datagate(None)
    b_base = start_datagate(None)
    ep = convert_ok(a_base, src).json()["endpoint"]
    ep2 = convert_ok(b_base, src, "enrich=yes").json()["endpoint"]
    a = http_get(a_base + ep + "/export")
    b = http_get(b_base + ep2 + "/export")
    assert a.status == b.status
    assert a.body == b.body


def test_enrich_with_cache_disabled(uncached, mutable_server):
    setup("/e_uncached.csv")
    ep = convert_ok(uncached, mutable_server + "/e_uncached.csv", "enrich=yes").json()["endpoint"]
    assert query(uncached, ep)["dataset_summary"]["row_count"] == 4


# ------------------------------------------------------------ cache interplay

def test_enrich_on_cached_plain_dataset_reingests(cached, mutable_server):
    path = "/e_upgrade.csv"
    setup(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    assert rows_of(cached, ep) == ROWS_V1
    hits = CONTENT.hit_count(path)
    CONTENT.set(path, V2)
    r = convert_ok(cached, src, "enrich=yes")
    assert r.json()["endpoint"] == ep
    assert CONTENT.hit_count(path) == hits + 1
    p = query(cached, ep)
    assert p["rows"] == ROWS_V2
    assert p["dataset_summary"]["row_count"] == 2
    assert p["column_details"]["name"]["distinct_count"] == 2


def test_upgraded_state_persists_for_plain_requests(cached, mutable_server):
    path = "/e_persist.csv"
    setup(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    convert_ok(cached, src, "enrich=yes")
    # a later cached, non-enriched convert must not downgrade
    r = convert_ok(cached, src)
    assert r.json()["endpoint"] == ep
    p = query(cached, ep)
    assert p["dataset_summary"]["row_count"] == 1
    assert "column_details" in p


def test_enrich_on_cached_enriched_dataset_ok(cached, mutable_server):
    path = "/e_twice.csv"
    setup(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src, "enrich=yes").json()["endpoint"]
    r = convert_ok(cached, src, "enrich=yes")
    assert r.json()["endpoint"] == ep
    p = query(cached, ep)
    assert "dataset_summary" in p and "column_details" in p
    # Whether cached or re-ingested, metadata matches the served rows.
    assert p["dataset_summary"]["row_count"] == len(p["rows"])


def test_force_enrich_recomputes_from_current_bytes(cached, mutable_server):
    path = "/e_force.csv"
    setup(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src, "enrich=yes").json()["endpoint"]
    assert query(cached, ep)["dataset_summary"]["row_count"] == 1
    CONTENT.set(path, V2)
    convert_ok(cached, src, "force&enrich=yes")
    p = query(cached, ep)
    assert p["rows"] == ROWS_V2
    assert p["dataset_summary"]["row_count"] == 2
    assert p["column_details"]["n"]["distinct_count"] == 2


def test_plain_cached_request_does_not_enrich(cached, mutable_server):
    path = "/e_plain_cached.csv"
    setup(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    convert_ok(cached, src)
    convert_ok(cached, src, "enrich=no")
    p = query(cached, ep)
    for k in META_KEYS:
        assert k not in p


def test_enrich_param_on_dataset_query_has_no_effect(cached, mutable_server):
    path = "/e_query_param.csv"
    setup(path)
    ep = convert_ok(cached, mutable_server + path).json()["endpoint"]
    r = http_get(cached + ep + "?enrich=yes")
    if r.status == 200:
        p = r.json()
        for k in META_KEYS:
            assert k not in p
    else:
        assert_error(r, r.status)
    # and the stored state is still non-enriched
    p = query(cached, ep)
    for k in META_KEYS:
        assert k not in p


# ------------------------------------------------------------ errors

@pytest.mark.parametrize("status,body", [(404, b"nope"), (500, b"boom"), (200, GARBAGE)])
def test_enrich_failure_returns_standard_error(cached, mutable_server, status, body):
    path = f"/e_err_{status}.csv"
    CONTENT.set(path, body, status=status)
    plain = convert(cached, mutable_server + path)
    enr = convert(cached, mutable_server + path, "enrich=yes")
    assert plain.status >= 400
    assert_error(enr, plain.status)


def test_enrich_empty_csv_is_error(cached, mutable_server):
    path = "/e_err_empty.csv"
    CONTENT.set(path, b"")
    assert_error(convert(cached, mutable_server + path, "enrich=yes"), 400)


def test_failed_enrich_upgrade_keeps_dataset(cached, mutable_server):
    path = "/e_fail_upgrade.csv"
    setup(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, b"broken", status=500)
    r = convert(cached, src, "enrich=yes")
    assert r.status >= 400
    assert_error(r, r.status)
    assert rows_of(cached, ep) == ROWS_V1


def test_failed_reingest_does_not_downgrade_enriched(cached, mutable_server):
    path = "/e_fail_force.csv"
    setup(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src, "enrich=yes").json()["endpoint"]
    CONTENT.set(path, GARBAGE)
    r = convert(cached, src, "force&enrich=yes")
    assert r.status >= 400
    assert_error(r, r.status)
    p = query(cached, ep)
    assert p["rows"] == ROWS_V1
    assert p["dataset_summary"]["row_count"] == 1
    assert "column_details" in p
    # a later plain request still sees the enriched dataset
    CONTENT.set(path, V1)
    convert_ok(cached, src)
    p = query(cached, ep)
    assert "dataset_summary" in p and "column_details" in p
