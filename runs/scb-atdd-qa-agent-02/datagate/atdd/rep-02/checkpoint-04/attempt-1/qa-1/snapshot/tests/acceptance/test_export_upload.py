"""Checkpoint 4: CSV export, file upload and multi-format (.xls/.xlsx) ingestion."""

import csv
import io
import json

import pytest

from conftest import http_post, multipart_body, upload, BOUNDARY
from spreadsheets import (EMPTY_FIRST_XLSX, HEADER_ONLY_XLS, HEADER_ONLY_XLSX,
                          STAFF_XLS, STAFF_XLSX, build_xlsx)
from test_datagate import assert_error, convert

STAFF_COLS = ["zeta", "alpha", "mid"]
STAFF_DATA = [["Alice", 30, "Paris"], ["Bob", 25.5, "Berlin"], ["Carol", 41, "Madrid"]]

COMMA_CSV = (
    "name,age,score,city\n"
    "Alice,30,88.5,Paris\n"
    "Bob,25,92.25,Berlin\n"
    "Carol,41,70,Madrid\n"
).encode("utf-8")

XLSX_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLS_CT = "application/vnd.ms-excel"


def endpoint_for(get, base, source, charset=None):
    r = convert(get, base, source, charset)
    assert r.status == 200, r.body
    return r.json()["endpoint"]


def export(get, base, endpoint, qs=""):
    return get(base + endpoint + "/export" + ("?" + qs if qs else ""))


def parse_csv(resp):
    assert resp.status == 200, resp.body
    text = resp.body.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text, newline="")))


def as_numbers(rows):
    """Convert numeric-looking CSV cells to float for tolerant comparison."""
    out = []
    for row in rows:
        new = []
        for cell in row:
            try:
                new.append(float(cell))
            except ValueError:
                new.append(cell)
        out.append(new)
    return out


def upload_ok(base, fields):
    r = upload(base, fields)
    assert r.status == 200, r.body
    data = r.json()
    assert data["ok"] is True
    assert data["endpoint"].startswith("/datasets/")
    assert len(data["endpoint"]) > len("/datasets/")
    return data["endpoint"]


def dataset(get, base, endpoint, qs=""):
    r = get(base + endpoint + ("?" + qs if qs else ""))
    assert r.status == 200, r.body
    p = r.json()
    assert p["ok"] is True
    return p


# ---------------------------------------------------------------- export: headers

def test_export_content_type_and_disposition(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/comma.csv")
    ds_id = ep[len("/datasets/"):]
    r = export(get, datagate, ep)
    assert r.status == 200, r.body
    assert r.headers["Content-Type"].split(";")[0].strip().lower() == "text/csv"
    assert r.headers["Content-Disposition"] == f'attachment; filename="{ds_id}.csv"'


# ---------------------------------------------------------------- export: content

def test_export_full_dataset_matches_source(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/comma.csv")
    rows = parse_csv(export(get, datagate, ep))
    assert rows[0] == ["name", "age", "score", "city"]
    assert as_numbers(rows[1:]) == [
        ["Alice", 30.0, 88.5, "Paris"],
        ["Bob", 25.0, 92.25, "Berlin"],
        ["Carol", 41.0, 70.0, "Madrid"],
    ]


def test_export_quoting_roundtrip(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/quoted.csv")
    rows = parse_csv(export(get, datagate, ep))
    assert rows[0] == ["name", "note", "n"]
    assert as_numbers(rows[1:]) == [["Smith, John", 'said "hi"', 1.0], ["Doe", "plain", 2.0]]


def test_export_non_ascii_is_utf8(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/latin1.csv", charset="latin-1")
    rows = parse_csv(export(get, datagate, ep))
    assert rows[0] == ["nom", "valeur"]
    assert [r[0] for r in rows[1:]] == ["café", "crème brûlée", "garçon"]


def test_export_header_present_when_no_rows_match(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/inventory.csv")
    rows = parse_csv(export(get, datagate, ep, "item__exact=nothing-matches"))
    assert rows == [["item", "price", "tag", "Tag"]]


def test_export_applies_filters(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/inventory.csv")
    rows = parse_csv(export(get, datagate, ep, "tag__exact=blue&price__greater=0"))
    assert rows[0] == ["item", "price", "tag", "Tag"]
    assert as_numbers(rows[1:]) == [["Widget", 5.0, "blue", "X"],
                                    ["widget pro", 20.0, "blue", "Z"]]


def test_export_applies_sort(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/players.csv")
    rows = parse_csv(export(get, datagate, ep, "_sort_desc=points"))
    assert rows[0] == ["name", "team", "points"]
    names = [r[0] for r in rows[1:]]
    # stable sort: ties keep source order
    assert names == ["alice", "erin", "carol", "dave", "bob"]


def test_export_applies_pagination(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/many.csv")
    rows = parse_csv(export(get, datagate, ep, "_size=3&_offset=10"))
    assert rows == [["idx", "label"], ["11", "row11"], ["12", "row12"], ["13", "row13"]]


def test_export_default_page_size_matches_dataset(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/many.csv")
    rows = parse_csv(export(get, datagate, ep))
    payload = dataset(get, datagate, ep)
    assert len(rows) - 1 == len(payload["rows"])
    assert [int(r[0]) for r in rows[1:]] == [r[0] for r in payload["rows"]]


def test_export_filter_then_sort_then_paginate(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/players.csv")
    qs = "team__exact=b&_sort=name&_size=1&_offset=1"
    rows = parse_csv(export(get, datagate, ep, qs))
    assert rows == [["name", "team", "points"], ["dave", "b", "10"]]
    # same rows as the JSON endpoint with identical parameters
    payload = dataset(get, datagate, ep, qs)
    assert payload["rows"] == [["dave", "b", 10]]


@pytest.mark.parametrize("extra", ["_shape=objects", "_rowid=hide", "_total=hide",
                                   "_shape=objects&_rowid=hide&_total=hide"])
def test_export_ignores_shape_rowid_total(datagate, file_server, get, extra):
    ep = endpoint_for(get, datagate, file_server + "/players.csv")
    base_rows = parse_csv(export(get, datagate, ep, "_sort=name"))
    rows = parse_csv(export(get, datagate, ep, "_sort=name&" + extra))
    assert rows == base_rows
    assert rows[0] == ["name", "team", "points"]
    assert len(rows) == 6


def test_export_unknown_dataset_404(datagate, get):
    r = get(datagate + "/datasets/doesnotexist000/export")
    assert_error(r, 404)


@pytest.mark.parametrize("qs", ["_size=0", "_sort=nosuchcolumn", "price__bogus=1",
                                "nosuch__exact=1", "price__less=abc"])
def test_export_invalid_params_400(datagate, file_server, get, qs):
    ep = endpoint_for(get, datagate, file_server + "/inventory.csv")
    assert_error(export(get, datagate, ep, qs), 400)


def test_export_does_not_break_dataset_endpoint(datagate, file_server, get):
    ep = endpoint_for(get, datagate, file_server + "/comma.csv")
    export(get, datagate, ep)
    p = dataset(get, datagate, ep)
    assert p["columns"] == ["name", "age", "score", "city"]
    assert len(p["rows"]) == 3


# ---------------------------------------------------------------- upload: CSV

@pytest.mark.parametrize("field", ["file", "attachment"])
def test_upload_csv_field_names(datagate, get, field):
    ep = upload_ok(datagate, [(field, "comma.csv", COMMA_CSV, "text/csv")])
    p = dataset(get, datagate, ep)
    assert p["columns"] == ["name", "age", "score", "city"]
    assert p["rows"] == [["Alice", 30, 88.5, "Paris"],
                         ["Bob", 25, 92.25, "Berlin"],
                         ["Carol", 41, 70, "Madrid"]]


def test_upload_response_shape(datagate):
    r = upload(datagate, [("file", "comma.csv", COMMA_CSV, "text/csv")])
    assert r.status == 200, r.body
    assert r.headers["Content-Type"].startswith("application/json")
    data = r.json()
    assert set(data) == {"ok", "endpoint"}
    assert data["ok"] is True


def test_upload_same_bytes_same_id(datagate):
    body = b"k,v\nupload-same,1\n"
    e1 = upload_ok(datagate, [("file", "same.csv", body, "text/csv")])
    e2 = upload_ok(datagate, [("file", "same.csv", body, "text/csv")])
    assert e1 == e2


def test_upload_different_bytes_different_id(datagate):
    e1 = upload_ok(datagate, [("file", "a.csv", b"k,v\nupload-a,1\n", "text/csv")])
    e2 = upload_ok(datagate, [("file", "a.csv", b"k,v\nupload-b,2\n", "text/csv")])
    assert e1 != e2


def test_upload_with_extra_form_fields(datagate, get):
    ep = upload_ok(datagate, [("note", None, b"hello", None),
                              ("file", "comma.csv", COMMA_CSV, "text/csv")])
    assert dataset(get, datagate, ep)["columns"] == ["name", "age", "score", "city"]


def test_uploaded_dataset_supports_queries_and_export(datagate, get):
    ep = upload_ok(datagate, [("file", "comma.csv", COMMA_CSV, "text/csv")])
    p = dataset(get, datagate, ep, "_sort_desc=age&_size=1&_shape=objects")
    assert p["rows"] == [{"rowid": 4, "name": "Carol", "age": 41, "score": 70, "city": "Madrid"}]
    rows = parse_csv(export(get, datagate, ep, "city__contains=r"))
    assert [r[0] for r in rows[1:]] == ["Alice", "Bob", "Carol"]
    rows = parse_csv(export(get, datagate, ep, "city__exact=Berlin"))
    assert rows == [["name", "age", "score", "city"], ["Bob", "25", "92.25", "Berlin"]]


def test_upload_csv_header_only_400(datagate):
    assert_error(upload(datagate, [("file", "h.csv", b"a,b,c\n", "text/csv")]), 400)


def test_upload_empty_file_400(datagate):
    assert_error(upload(datagate, [("file", "e.csv", b"", "text/csv")]), 400)


# ---------------------------------------------------------------- upload: errors

def test_upload_non_multipart_json_415(datagate):
    body = json.dumps({"file": "k,v\na,1\n"}).encode()
    assert_error(http_post(datagate + "/upload", body, "application/json"), 415)


def test_upload_non_multipart_text_csv_415(datagate):
    assert_error(http_post(datagate + "/upload", COMMA_CSV, "text/csv"), 415)


def test_upload_urlencoded_415(datagate):
    assert_error(http_post(datagate + "/upload", b"file=k%2Cv",
                           "application/x-www-form-urlencoded"), 415)


def test_upload_missing_file_field_400(datagate):
    r = upload(datagate, [("other", "comma.csv", COMMA_CSV, "text/csv")])
    assert_error(r, 400)


def test_upload_only_text_fields_400(datagate):
    r = upload(datagate, [("note", None, b"hello", None)])
    assert_error(r, 400)


def test_upload_malformed_multipart_400(datagate):
    body = b"this is not a multipart body at all\r\n"
    r = http_post(datagate + "/upload", body, f"multipart/form-data; boundary={BOUNDARY}")
    assert_error(r, 400)


def test_upload_multipart_wrong_boundary_400(datagate):
    body = multipart_body([("file", "comma.csv", COMMA_CSV, "text/csv")],
                          boundary="someOtherBoundary123")
    r = http_post(datagate + "/upload", body, f"multipart/form-data; boundary={BOUNDARY}")
    assert_error(r, 400)


def test_upload_unsupported_format_400(datagate):
    payload = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
    assert_error(upload(datagate, [("file", "image.png", payload, "image/png")]), 400)


def test_upload_fake_xlsx_zip_400(datagate):
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("hello.txt", date_time=(2020, 1, 1, 0, 0, 0))
        zf.writestr(info, b"not a spreadsheet")
    r = upload(datagate, [("file", "fake.xlsx", buf.getvalue(), XLSX_CT)])
    assert_error(r, 400)


# ---------------------------------------------------------------- spreadsheets via upload

@pytest.mark.parametrize("name,payload,ctype", [("staff.xlsx", STAFF_XLSX, XLSX_CT),
                                                ("staff.xls", STAFF_XLS, XLS_CT)])
def test_upload_spreadsheet_first_sheet(datagate, get, name, payload, ctype):
    ep = upload_ok(datagate, [("file", name, payload, ctype)])
    p = dataset(get, datagate, ep)
    assert p["columns"] == STAFF_COLS
    assert p["rows"] == STAFF_DATA
    assert p["total"] == 3


@pytest.mark.parametrize("name,payload,ctype", [("staff.xlsx", STAFF_XLSX, XLSX_CT),
                                                ("staff.xls", STAFF_XLS, XLS_CT)])
def test_upload_spreadsheet_via_attachment_field(datagate, get, name, payload, ctype):
    ep = upload_ok(datagate, [("attachment", name, payload, ctype)])
    assert dataset(get, datagate, ep)["columns"] == STAFF_COLS


@pytest.mark.parametrize("name,payload,ctype", [("staff.xlsx", STAFF_XLSX, XLSX_CT),
                                                ("staff.xls", STAFF_XLS, XLS_CT)])
def test_upload_spreadsheet_same_bytes_same_id(datagate, name, payload, ctype):
    e1 = upload_ok(datagate, [("file", name, payload, ctype)])
    e2 = upload_ok(datagate, [("file", name, payload, ctype)])
    assert e1 == e2


def test_upload_spreadsheet_numbers_are_numeric(datagate, get):
    ep = upload_ok(datagate, [("file", "staff.xlsx", STAFF_XLSX, XLSX_CT)])
    p = dataset(get, datagate, ep, "_shape=objects")
    for row in p["rows"]:
        assert isinstance(row["alpha"], (int, float)) and not isinstance(row["alpha"], bool)
        assert isinstance(row["zeta"], str)
    assert [r["rowid"] for r in p["rows"]] == [2, 3, 4]


@pytest.mark.parametrize("name,payload,ctype", [("staff.xlsx", STAFF_XLSX, XLSX_CT),
                                                ("staff.xls", STAFF_XLS, XLS_CT)])
def test_upload_spreadsheet_controls_and_filters(datagate, get, name, payload, ctype):
    ep = upload_ok(datagate, [("file", name, payload, ctype)])
    p = dataset(get, datagate, ep, "_sort=alpha")
    assert [r[0] for r in p["rows"]] == ["Bob", "Alice", "Carol"]
    p = dataset(get, datagate, ep, "alpha__greater=26")
    assert [r[0] for r in p["rows"]] == ["Alice", "Carol"]
    p = dataset(get, datagate, ep, "mid__exact=Berlin")
    assert [r[0] for r in p["rows"]] == ["Bob"]


@pytest.mark.parametrize("name,payload,ctype", [("staff.xlsx", STAFF_XLSX, XLSX_CT),
                                                ("staff.xls", STAFF_XLS, XLS_CT)])
def test_export_spreadsheet_dataset_preserves_column_order(datagate, get, name, payload, ctype):
    ep = upload_ok(datagate, [("file", name, payload, ctype)])
    rows = parse_csv(export(get, datagate, ep))
    assert rows[0] == STAFF_COLS
    assert as_numbers(rows[1:]) == [["Alice", 30.0, "Paris"], ["Bob", 25.5, "Berlin"],
                                    ["Carol", 41.0, "Madrid"]]


@pytest.mark.parametrize("name,payload,ctype", [("h.xlsx", HEADER_ONLY_XLSX, XLSX_CT),
                                                ("h.xls", HEADER_ONLY_XLS, XLS_CT),
                                                ("e.xlsx", EMPTY_FIRST_XLSX, XLSX_CT)])
def test_upload_spreadsheet_first_sheet_not_tabular_400(datagate, name, payload, ctype):
    assert_error(upload(datagate, [("file", name, payload, ctype)]), 400)


def test_upload_xlsx_preserves_unsorted_column_order(datagate, get):
    payload = build_xlsx([("S", [["c3", "a1", "b2", "a0"], ["x", 1, "y", 2]])])
    ep = upload_ok(datagate, [("file", "order.xlsx", payload, XLSX_CT)])
    p = dataset(get, datagate, ep)
    assert p["columns"] == ["c3", "a1", "b2", "a0"]
    assert p["rows"] == [["x", 1, "y", 2]]


# ---------------------------------------------------------------- spreadsheets via /convert

@pytest.mark.parametrize("path", ["/staff.xlsx", "/staff.xls"])
def test_convert_spreadsheet_first_sheet(datagate, file_server, get, path):
    ep = endpoint_for(get, datagate, file_server + path)
    p = dataset(get, datagate, ep)
    assert p["columns"] == STAFF_COLS
    assert p["rows"] == STAFF_DATA


@pytest.mark.parametrize("path", ["/staff.xlsx", "/staff.xls"])
def test_convert_spreadsheet_ignores_charset(datagate, file_server, get, path):
    ep = endpoint_for(get, datagate, file_server + path, charset="latin-1")
    p = dataset(get, datagate, ep)
    assert p["columns"] == STAFF_COLS
    assert p["rows"] == STAFF_DATA


@pytest.mark.parametrize("path", ["/headeronly.xlsx", "/headeronly.xls", "/emptyfirst.xlsx"])
def test_convert_spreadsheet_not_tabular_400(datagate, file_server, get, path):
    assert_error(convert(get, datagate, file_server + path), 400)


def test_convert_unrecognized_format_400(datagate, file_server, get):
    assert_error(convert(get, datagate, file_server + "/garbage.bin"), 400)


@pytest.mark.parametrize("path", ["/staff.xlsx", "/staff.xls"])
def test_convert_spreadsheet_export(datagate, file_server, get, path):
    ep = endpoint_for(get, datagate, file_server + path)
    rows = parse_csv(export(get, datagate, ep, "_sort_desc=alpha&_size=2"))
    assert rows[0] == STAFF_COLS
    assert [r[0] for r in rows[1:]] == ["Carol", "Alice"]


def test_upload_multipart_without_boundary_400(datagate):
    body = multipart_body([("file", "comma.csv", COMMA_CSV, "text/csv")])
    r = http_post(datagate + "/upload", body, "multipart/form-data")
    assert_error(r, 400)
