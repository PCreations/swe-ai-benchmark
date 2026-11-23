"""Acceptance tests for CSV export, file upload and spreadsheet ingestion."""

import csv
import io
import json
import os
import re

import pytest

from test_datagate import assert_error, load

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

PEOPLE_CSV = (
    b"name,age,city\n"
    b"Carol,40,Paris\n"
    b"Alice,30,Lyon\n"
    b"Bob,25,Paris\n"
    b"Dave,30,Nice\n"
    b"Eve,22,Lyon\n"
    b"Frank,30,Paris\n"
)
PEOPLE_HEADER = ["name", "age", "city"]
PEOPLE_ROWS = [
    ["Carol", "40", "Paris"],
    ["Alice", "30", "Lyon"],
    ["Bob", "25", "Paris"],
    ["Dave", "30", "Nice"],
    ["Eve", "22", "Lyon"],
    ["Frank", "30", "Paris"],
]

# Content of the first worksheet of people.xlsx / people.xls
SHEET_COLUMNS = ["name", "age", "score", "city"]
SHEET_ROWS = [
    ["Alice", 30, 4.5, "Paris"],
    ["Bob", 25, 3.25, "Lyon"],
    ["Smith, John", 41, 0.5, "Paris"],
    ["Dave", 35, 2.75, "Nice"],
]


def read_data(name):
    with open(os.path.join(DATA_DIR, name), "rb") as fh:
        return fh.read()


def multipart(fields, boundary="----datagateTestBoundary7MA4YWxkTrZu0gW"):
    """fields: list of (name, filename_or_None, content_bytes, content_type)."""
    parts = []
    for name, filename, content, ctype in fields:
        disp = f'form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        head = f"--{boundary}\r\nContent-Disposition: {disp}\r\n"
        if ctype:
            head += f"Content-Type: {ctype}\r\n"
        head += "\r\n"
        parts.append(head.encode("utf-8") + content + b"\r\n")
    body = b"".join(parts) + f"--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def json_body(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def upload(dg, content, filename="data.csv", field="file", ctype="application/octet-stream"):
    body, content_type = multipart([(field, filename, content, ctype)])
    status, headers, raw = dg.request("POST", "/upload", body=body,
                                      headers={"Content-Type": content_type})
    return status, headers, json_body(raw)


def upload_ok(dg, content, **kw):
    status, _, body = upload(dg, content, **kw)
    assert status == 200, body
    assert body["ok"] is True
    endpoint = body["endpoint"]
    assert re.fullmatch(r"/datasets/[^/?#]+", endpoint), endpoint
    return endpoint


def export(dg, endpoint, params=None):
    return dg.request("GET", endpoint + "/export", params=params)


def export_rows(dg, endpoint, params=None):
    status, headers, raw = export(dg, endpoint, params)
    assert status == 200, raw[:500]
    text = raw.decode("utf-8").lstrip("﻿")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    rows = [r for r in rows if r]
    return rows


def ok(dg, endpoint, params=None):
    status, _, body = dg.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


@pytest.fixture(scope="module")
def people(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/people.csv")
    return endpoint


# ======================================================== export

def test_export_headers(dg, people):
    status, headers, raw = export(dg, people)
    assert status == 200
    assert headers.get("Content-Type", "").split(";")[0].strip().lower() == "text/csv"
    ds_id = people.rsplit("/", 1)[1]
    disp = headers.get("Content-Disposition", "")
    assert disp.replace(" ", "") == f'attachment;filename="{ds_id}.csv"'
    assert raw


def test_export_full_dataset_source_order(dg, people):
    rows = export_rows(dg, people)
    assert rows[0] == PEOPLE_HEADER
    assert rows[1:] == PEOPLE_ROWS


def test_export_applies_filter(dg, people):
    rows = export_rows(dg, people, {"city__exact": "Paris"})
    assert rows[0] == PEOPLE_HEADER
    assert rows[1:] == [PEOPLE_ROWS[0], PEOPLE_ROWS[2], PEOPLE_ROWS[5]]


def test_export_applies_sort(dg, people):
    rows = export_rows(dg, people, {"_sort_desc": "name"})
    assert rows[0] == PEOPLE_HEADER
    assert [r[0] for r in rows[1:]] == ["Frank", "Eve", "Dave", "Carol", "Bob", "Alice"]


def test_export_filter_sort_paginate_order(dg, people):
    params = {"city__exact": "Paris", "_sort": "age", "_size": "1", "_offset": "1"}
    rows = export_rows(dg, people, params)
    # Paris rows sorted by age: Bob 25, Frank 30, Carol 40 -> offset 1, size 1
    assert rows == [PEOPLE_HEADER, ["Frank", "30", "Paris"]]


def test_export_matches_json_rows(dg, people):
    params = {"age__greater": "24", "_sort": "name", "_size": "3"}
    body = ok(dg, people, params)
    rows = export_rows(dg, people, params)
    assert rows[0] == body["columns"]
    assert rows[1:] == [[str(v) for v in r] for r in body["rows"]]


def test_export_ignores_shape_rowid_total(dg, people):
    baseline = export_rows(dg, people, {"_size": "3"})
    for extra in ({"_shape": "objects"}, {"_rowid": "hide"}, {"_total": "hide"},
                  {"_shape": "objects", "_rowid": "hide", "_total": "hide"}):
        params = {"_size": "3"}
        params.update(extra)
        assert export_rows(dg, people, params) == baseline


def test_export_empty_result_has_header_only(dg, people):
    rows = export_rows(dg, people, {"city__exact": "Berlin"})
    assert rows == [PEOPLE_HEADER]


def test_export_default_page_size(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/big.csv")
    rows = export_rows(dg, endpoint)
    assert rows[0] == ["n", "square", "tag"]
    assert len(rows) == 101
    assert rows[1] == ["1", "1", "t1"]
    assert rows[100] == ["100", "10000", "t100"]


def test_export_quoting_roundtrip(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/comma.csv")
    rows = export_rows(dg, endpoint)
    assert rows[0] == ["name", "age", "score", "start"]
    assert rows[3][0] == "Smith, John"
    assert len(rows) == 4
    assert all(len(r) == 4 for r in rows)


def test_export_non_ascii(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/utf8.csv")
    rows = export_rows(dg, endpoint)
    assert rows == [["nom", "ville"], ["José", "Besançon"], ["Renée", "Orléans"]]


def test_export_unknown_dataset_404(dg):
    status, _, raw = export(dg, "/datasets/doesnotexist0000")
    assert_error(status, json_body(raw), 404)


@pytest.mark.parametrize("params", [
    {"_size": "0"},
    {"_sort": "nope"},
    {"age__between": "3"},
    {"nope__exact": "x"},
    {"age__less": "abc"},
])
def test_export_invalid_params_400(dg, people, params):
    status, _, raw = export(dg, people, params)
    assert_error(status, json_body(raw), 400)


# ======================================================== upload

def test_upload_csv_file_field(dg):
    endpoint = upload_ok(dg, PEOPLE_CSV, filename="people.csv", ctype="text/csv")
    body = ok(dg, endpoint)
    assert body["columns"] == PEOPLE_HEADER
    assert body["rows"][0] == ["Carol", 40, "Paris"]
    assert len(body["rows"]) == 6


def test_upload_csv_attachment_field(dg):
    endpoint = upload_ok(dg, PEOPLE_CSV, filename="people.csv", field="attachment",
                         ctype="text/csv")
    body = ok(dg, endpoint)
    assert body["columns"] == PEOPLE_HEADER
    assert len(body["rows"]) == 6


def test_upload_response_shape(dg):
    status, _, body = upload(dg, b"k,v\nq,1\n", filename="kv.csv")
    assert status == 200
    assert set(body.keys()) == {"ok", "endpoint"}
    assert body["ok"] is True
    assert body["endpoint"].startswith("/datasets/")


def test_upload_same_bytes_same_id(dg):
    content = b"alpha,beta\n1,2\n3,4\n"
    first = upload_ok(dg, content, filename="same.csv")
    second = upload_ok(dg, content, filename="same.csv")
    assert first == second


def test_upload_different_bytes_different_id(dg):
    a = upload_ok(dg, b"alpha,beta\n1,2\n", filename="d.csv")
    b = upload_ok(dg, b"alpha,beta\n5,6\n", filename="d.csv")
    assert a != b
    assert ok(dg, a)["rows"] == [[1, 2]]
    assert ok(dg, b)["rows"] == [[5, 6]]


def test_upload_with_extra_form_fields(dg):
    body, ctype = multipart([
        ("comment", None, b"hello", None),
        ("file", "x.csv", b"p,q\nfoo,bar\n", "text/csv"),
    ])
    status, _, raw = dg.request("POST", "/upload", body=body, headers={"Content-Type": ctype})
    data = json_body(raw)
    assert status == 200, data
    assert ok(dg, data["endpoint"])["rows"] == [["foo", "bar"]]


def test_uploaded_dataset_supports_controls_and_export(dg):
    endpoint = upload_ok(dg, PEOPLE_CSV, filename="people.csv")
    body = ok(dg, endpoint, {"city__exact": "Lyon", "_sort": "age"})
    assert body["rows"] == [["Eve", 22, "Lyon"], ["Alice", 30, "Lyon"]]
    rows = export_rows(dg, endpoint, {"city__exact": "Lyon", "_sort": "age"})
    assert rows == [PEOPLE_HEADER, ["Eve", "22", "Lyon"], ["Alice", "30", "Lyon"]]


def test_upload_non_multipart_json_415(dg):
    status, _, raw = dg.request("POST", "/upload", body=b'{"file": "x"}',
                                headers={"Content-Type": "application/json"})
    assert_error(status, json_body(raw), 415)


def test_upload_non_multipart_raw_csv_415(dg):
    status, _, raw = dg.request("POST", "/upload", body=PEOPLE_CSV,
                                headers={"Content-Type": "text/csv"})
    assert_error(status, json_body(raw), 415)


def test_upload_urlencoded_415(dg):
    status, _, raw = dg.request("POST", "/upload", body=b"file=a%2Cb%0A1%2C2",
                                headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert_error(status, json_body(raw), 415)


def test_upload_missing_file_field_400(dg):
    body, ctype = multipart([("other", "x.csv", PEOPLE_CSV, "text/csv")])
    status, _, raw = dg.request("POST", "/upload", body=body, headers={"Content-Type": ctype})
    assert_error(status, json_body(raw), 400)


def test_upload_multipart_without_boundary_400(dg):
    status, _, raw = dg.request("POST", "/upload", body=b"garbage",
                                headers={"Content-Type": "multipart/form-data"})
    assert_error(status, json_body(raw), 400)


def test_upload_malformed_multipart_body_400(dg):
    status, _, raw = dg.request(
        "POST", "/upload", body=b"this is not a multipart body at all",
        headers={"Content-Type": "multipart/form-data; boundary=XYZboundary"})
    assert_error(status, json_body(raw), 400)


def test_upload_unsupported_format_400(dg):
    content = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + bytes(range(256)) * 4
    status, _, body = upload(dg, content, filename="image.png", ctype="image/png")
    assert_error(status, body, 400)


def test_upload_empty_file_400(dg):
    status, _, body = upload(dg, b"", filename="empty.csv")
    assert_error(status, body, 400)


def test_upload_header_only_csv_400(dg):
    status, _, body = upload(dg, b"a,b,c\n", filename="h.csv")
    assert_error(status, body, 400)


# ======================================================== spreadsheets

@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_first_sheet(dg, fixture_server, name):
    _, data = load(dg, fixture_server + "/" + name)
    assert data["columns"] == SHEET_COLUMNS
    assert data["rows"] == SHEET_ROWS


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_upload_spreadsheet_first_sheet(dg, name):
    endpoint = upload_ok(dg, read_data(name), filename=name)
    data = ok(dg, endpoint)
    assert data["columns"] == SHEET_COLUMNS
    assert data["rows"] == SHEET_ROWS


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_upload_spreadsheet_same_bytes_same_id(dg, name):
    first = upload_ok(dg, read_data(name), filename=name)
    second = upload_ok(dg, read_data(name), filename=name)
    assert first == second


def test_spreadsheet_supports_filter_and_sort(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/people.xlsx")
    body = ok(dg, endpoint, {"city__exact": "Paris", "_sort_desc": "age"})
    assert body["rows"] == [SHEET_ROWS[2], SHEET_ROWS[0]]
    body = ok(dg, endpoint, {"score__less": "3", "_sort": "score"})
    assert [r[0] for r in body["rows"]] == ["Smith, John", "Dave"]


def test_spreadsheet_export(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/people.xlsx")
    rows = export_rows(dg, endpoint, {"_sort": "name"})
    assert rows[0] == SHEET_COLUMNS
    assert [r[0] for r in rows[1:]] == ["Alice", "Bob", "Dave", "Smith, John"]
    assert rows[4] == ["Smith, John", "41", "0.5", "Paris"]


def test_spreadsheet_ignores_charset(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/people.xlsx", charset="utf-16")
    assert status == 200, body
    data = ok(dg, body["endpoint"])
    assert data["columns"] == SHEET_COLUMNS
    assert data["rows"] == SHEET_ROWS


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls", "empty_first.xlsx"])
def test_convert_non_tabular_first_sheet_400(dg, fixture_server, name):
    status, _, body = dg.convert(fixture_server + "/" + name)
    assert_error(status, body, 400)


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls", "empty_first.xlsx"])
def test_upload_non_tabular_first_sheet_400(dg, name):
    status, _, body = upload(dg, read_data(name), filename=name)
    assert_error(status, body, 400)


def test_convert_unrecognized_format_400(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/binary.bin")
    assert_error(status, body, 400)


def test_convert_csv_still_works(dg, fixture_server):
    _, data = load(dg, fixture_server + "/semicolon.csv")
    assert data["columns"] == ["city", "population", "area"]
    assert data["rows"][0] == ["Paris", 2148000, 105.4]
