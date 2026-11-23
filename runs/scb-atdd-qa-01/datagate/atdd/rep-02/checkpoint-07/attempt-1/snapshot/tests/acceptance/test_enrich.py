"""Acceptance tests for optional dataset enrichment (`/convert?...&enrich=yes`)."""

import os

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    V1, V2, V1_ROWS, V2_ROWS, cached, uncached, origin, convert_raw, ok_convert, q,
)
from test_datagate import assert_error

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

ENR = (
    b"name,age,score,city\n"
    b"Alice,30,4.5,Paris\n"
    b"Bob,25,3.25,Lyon\n"
    b"Carol,30,1.5,Paris\n"
)
ENR_COLUMNS = ["name", "age", "score", "city"]
ENR_ROWS = [["Alice", 30, 4.5, "Paris"], ["Bob", 25, 3.25, "Lyon"], ["Carol", 30, 1.5, "Paris"]]

MISSING = b"name,city\nAlice,Paris\nBob,\nCarol,\n"

META_KEYS = ("dataset_summary", "column_details")


def read_data(name):
    with open(os.path.join(DATA_DIR, name), "rb") as fh:
        return fh.read()


def query(dg, endpoint, params=None):
    status, _, body = dg.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


def assert_not_enriched(body):
    for key in META_KEYS:
        assert key not in body, body


def assert_summary(body, filetype, row_count, column_count):
    summary = body["dataset_summary"]
    assert isinstance(summary, dict)
    assert summary["filetype"] == filetype
    assert summary["row_count"] == row_count
    assert summary["column_count"] == column_count


def check_v1_meta(body):
    assert_summary(body, "csv", 2, 2)
    details = body["column_details"]
    assert set(details) == {"name", "age"}
    assert details["name"]["type"] == "text"
    assert details["age"]["type"] == "integer"
    assert details["name"]["distinct_count"] == 2
    assert details["age"]["distinct_count"] == 2


def check_v2_meta(body):
    assert_summary(body, "csv", 3, 2)
    details = body["column_details"]
    assert set(details) == {"name", "age"}
    assert details["name"]["distinct_count"] == 3
    assert details["age"]["distinct_count"] == 3


# ---------------------------------------------------------------- enriched CSV

def test_enrich_success_response_shape(cached, origin):
    base, state = origin
    path = "/en_shape.csv"
    state.set(path, ENR)
    body = ok_convert(cached, q(base + path, "enrich=yes"))
    assert set(body.keys()) == {"ok", "endpoint"}
    assert body["endpoint"].startswith("/datasets/")


def test_enriched_csv_summary_and_details(cached, origin):
    base, state = origin
    path = "/en_csv.csv"
    state.set(path, ENR)
    ep = ok_convert(cached, q(base + path, "enrich=yes"))["endpoint"]
    body = query(cached, ep)
    assert body["columns"] == ENR_COLUMNS
    assert body["rows"] == ENR_ROWS
    assert body["total"] == 3
    assert_summary(body, "csv", 3, 4)
    details = body["column_details"]
    assert set(details) == set(ENR_COLUMNS)
    assert details["name"] == {**details["name"], "type": "text",
                               "distinct_count": 3, "missing_count": 0}
    assert details["age"] == {**details["age"], "type": "integer",
                              "distinct_count": 2, "missing_count": 0}
    assert details["score"] == {**details["score"], "type": "float",
                                "distinct_count": 3, "missing_count": 0}
    assert details["city"] == {**details["city"], "type": "text",
                               "distinct_count": 2, "missing_count": 0}


def test_enriched_csv_missing_count(cached, origin):
    base, state = origin
    path = "/en_missing.csv"
    state.set(path, MISSING)
    ep = ok_convert(cached, q(base + path, "enrich=yes"))["endpoint"]
    body = query(cached, ep)
    assert_summary(body, "csv", 3, 2)
    details = body["column_details"]
    assert details["name"]["missing_count"] == 0
    assert details["city"]["missing_count"] == 2
    assert details["name"]["type"] == "text"
    assert details["city"]["type"] == "text"


def test_enriched_type_labels_are_known(cached, origin):
    base, state = origin
    path = "/en_labels.csv"
    state.set(path, b"a,b,c\n1,1.5,x\n2.5,2,y\n,3,\n")
    ep = ok_convert(cached, q(base + path, "enrich=yes"))["endpoint"]
    body = query(cached, ep)
    for col in ("a", "b", "c"):
        assert body["column_details"][col]["type"] in ("text", "number", "integer", "float")
    assert body["column_details"]["c"]["type"] == "text"


def test_enriched_query_controls_unchanged(cached, origin):
    base, state = origin
    plain_path = "/en_ctrl_plain.csv"
    enr_path = "/en_ctrl_enr.csv"
    state.set(plain_path, ENR)
    state.set(enr_path, ENR)
    plain_ep = ok_convert(cached, q(base + plain_path))["endpoint"]
    enr_ep = ok_convert(cached, q(base + enr_path, "enrich=yes"))["endpoint"]
    for params in [None, {"_size": "1", "_offset": "1"}, {"city__exact": "Paris"},
                   {"_shape": "objects", "_sort_desc": "age"}, {"_total": "hide"}]:
        plain = query(cached, plain_ep, params)
        enr = query(cached, enr_ep, params)
        assert_not_enriched(plain)
        for key in ("ok", "columns", "rows"):
            assert enr[key] == plain[key], (params, key)
        assert ("total" in enr) == ("total" in plain)
        if "total" in plain:
            assert enr["total"] == plain["total"]
        assert isinstance(enr["query_ms"], (int, float)) and enr["query_ms"] >= 0
        # Metadata describes the stored dataset, not the query page.
        assert_summary(enr, "csv", 3, 4)
        assert set(enr["column_details"]) == set(ENR_COLUMNS)


def test_non_enriched_omits_metadata(cached, origin):
    base, state = origin
    path = "/en_plain.csv"
    state.set(path, ENR)
    ep = ok_convert(cached, q(base + path))["endpoint"]
    body = query(cached, ep)
    assert_not_enriched(body)
    assert body["rows"] == ENR_ROWS


# ---------------------------------------------------------------- trigger

@pytest.mark.parametrize("flag", [
    "enrich", "enrich=", "enrich=YES", "enrich=Yes", "enrich=true", "enrich=1",
    "enrich=on", "enrich=no", "enrich=%20yes", "enrich=yes%20", "enrich=y",
])
def test_only_exact_yes_enables(cached, origin, flag):
    base, state = origin
    path = "/en_trig_" + flag.replace("=", "_").replace("%", "p") + ".csv"
    state.set(path, ENR)
    body = ok_convert(cached, q(base + path, flag))
    assert set(body.keys()) == {"ok", "endpoint"}
    assert_not_enriched(query(cached, body["endpoint"]))


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("fname", ["people.xlsx", "people.xls"])
def test_enriched_spreadsheet_summary_only(cached, origin, fname):
    base, state = origin
    path = "/en_sheet_" + fname
    state.set(path, read_data(fname))
    ep = ok_convert(cached, q(base + path, "enrich=yes"))["endpoint"]
    body = query(cached, ep)
    assert body["columns"] == ["name", "age", "score", "city"]
    assert len(body["rows"]) == 4
    assert body["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in body


@pytest.mark.parametrize("fname", ["people.xlsx", "people.xls"])
def test_non_enriched_spreadsheet_omits_metadata(cached, origin, fname):
    base, state = origin
    path = "/en_sheet_plain_" + fname
    state.set(path, read_data(fname))
    ep = ok_convert(cached, q(base + path))["endpoint"]
    assert_not_enriched(query(cached, ep))


# ---------------------------------------------------------------- cache interplay

def test_enrich_upgrades_cached_plain_dataset(cached, origin):
    base, state = origin
    path = "/en_upgrade.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src))
    assert_not_enriched(query(cached, first["endpoint"]))
    assert state.count(path) == 1
    state.set(path, V2)
    upgraded = ok_convert(cached, q(src, "enrich=yes"))
    assert state.count(path) == 2
    assert upgraded["endpoint"] == first["endpoint"]
    body = query(cached, first["endpoint"])
    assert body["rows"] == V2_ROWS
    check_v2_meta(body)
    # A later plain request is served from cache and keeps the enriched state.
    state.set(path, V1)
    again = ok_convert(cached, q(src))
    assert again == upgraded
    assert state.count(path) == 2
    body = query(cached, first["endpoint"])
    assert body["rows"] == V2_ROWS
    check_v2_meta(body)


def test_enrich_on_cached_enriched_keeps_state(cached, origin):
    base, state = origin
    path = "/en_twice.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src, "enrich=yes"))
    check_v1_meta(query(cached, first["endpoint"]))
    second = ok_convert(cached, q(src, "enrich=yes"))
    assert second == first
    body = query(cached, first["endpoint"])
    assert "dataset_summary" in body and "column_details" in body
    assert body["rows"] == V1_ROWS


def test_plain_request_does_not_change_enriched_state(cached, origin):
    base, state = origin
    path = "/en_keep.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src, "enrich=yes"))
    for flag in ("enrich=no", "enrich", "enrich=YES"):
        again = ok_convert(cached, q(src, flag))
        assert again == first
    plain = ok_convert(cached, q(src))
    assert plain == first
    assert state.count(path) == 1
    check_v1_meta(query(cached, first["endpoint"]))


def test_force_enrich_recomputes_metadata(cached, origin):
    base, state = origin
    path = "/en_force.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src, "enrich=yes"))
    check_v1_meta(query(cached, first["endpoint"]))
    state.set(path, V2)
    forced = ok_convert(cached, q(src, "force", "enrich=yes"))
    assert forced["endpoint"] == first["endpoint"]
    assert state.count(path) == 2
    body = query(cached, first["endpoint"])
    assert body["rows"] == V2_ROWS
    check_v2_meta(body)


def test_uncached_enrich_recomputes_each_time(uncached, origin):
    base, state = origin
    path = "/en_uncached.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(uncached, q(src, "enrich=yes"))
    check_v1_meta(query(uncached, first["endpoint"]))
    state.set(path, V2)
    second = ok_convert(uncached, q(src, "enrich=yes"))
    assert second == first
    assert state.count(path) == 2
    body = query(uncached, first["endpoint"])
    assert body["rows"] == V2_ROWS
    check_v2_meta(body)


def test_enrich_param_ignored_on_dataset_query(cached, origin):
    base, state = origin
    path = "/en_query_param.csv"
    state.set(path, ENR)
    ep = ok_convert(cached, q(base + path))["endpoint"]
    body = query(cached, ep, {"enrich": "yes"})
    assert_not_enriched(body)
    assert body["rows"] == ENR_ROWS
    # Querying with enrich must not have changed stored state either.
    assert_not_enriched(query(cached, ep))


def test_enrich_param_ignored_on_upload(cached):
    from test_export_upload import multipart
    content = b"name,age\nUploadA,1\nUploadB,2\n"
    body, ctype = multipart([("file", "data.csv", content, "text/csv")])
    status, _, raw = cached.request("POST", "/upload", body=body,
                                    headers={"Content-Type": ctype},
                                    params={"enrich": "yes"})
    assert status == 200, raw
    import json
    endpoint = json.loads(raw.decode("utf-8"))["endpoint"]
    assert_not_enriched(query(cached, endpoint))


# ---------------------------------------------------------------- errors

def test_enrich_errors_are_standard(cached, origin):
    base, state = origin
    state.set("/en_err_500.csv", 500)
    status, body = convert_raw(cached, q(base + "/en_err_500.csv", "enrich=yes"))
    assert_error(status, body, 404)
    state.set("/en_err_empty.csv", b"")
    status, body = convert_raw(cached, q(base + "/en_err_empty.csv", "enrich=yes"))
    assert_error(status, body, 400)
    status, body = convert_raw(cached, "enrich=yes")
    assert_error(status, body, 400)


def test_failed_enrich_upgrade_keeps_plain_and_retries(cached, origin):
    base, state = origin
    path = "/en_fail_upgrade.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, 500)
    status, body = convert_raw(cached, q(src, "enrich=yes"))
    assert_error(status, body, 404)
    data = query(cached, first["endpoint"])
    assert data["rows"] == V1_ROWS
    # The failed upgrade must not be recorded as enriched: a new enrich=yes
    # request re-ingests and enriches.
    state.set(path, V2)
    upgraded = ok_convert(cached, q(src, "enrich=yes"))
    assert upgraded["endpoint"] == first["endpoint"]
    body = query(cached, first["endpoint"])
    assert body["rows"] == V2_ROWS
    check_v2_meta(body)


def test_failed_forced_enrich_keeps_enriched_dataset(cached, origin):
    base, state = origin
    path = "/en_fail_force.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src, "enrich=yes"))
    state.set(path, b"")
    status, body = convert_raw(cached, q(src, "force", "enrich=yes"))
    assert_error(status, body, 400)
    data = query(cached, first["endpoint"])
    assert data["rows"] == V1_ROWS
    check_v1_meta(data)
    state.set(path, 500)
    status, body = convert_raw(cached, q(src, "force", "enrich=yes"))
    assert_error(status, body, 404)
    check_v1_meta(query(cached, first["endpoint"]))
