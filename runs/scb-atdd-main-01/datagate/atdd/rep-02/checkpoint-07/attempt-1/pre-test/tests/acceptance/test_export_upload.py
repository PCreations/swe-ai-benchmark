"""Acceptance tests: CSV export, file upload, and spreadsheet ingestion."""

import csv
import io
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

from conftest import DATA_DIR

PEOPLE_HEADER = ["city", "name", "age"]
PEOPLE_TEXT = [["Paris", "Alice"], ["Lyon", "Bob"], ["Nice", "Carol"]]
PEOPLE_AGES = [30, 25, 41]


# ---------------------------------------------------------------- helpers

def raw_request(dg, method, path, body=None, headers=None, params=None, timeout=20):
    url = dg.base + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def as_json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def assert_error(status, body, expected):
    assert status == expected, body
    data = as_json(body)
    assert isinstance(data, dict), "error body must be JSON"
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


BOUNDARY = "----datagateTestBoundary7MA4YWxkTrZu0gW"


def multipart(fields):
    """fields: list of (name, filename_or_None, bytes)."""
    out = io.BytesIO()
    for name, filename, content in fields:
        out.write(f"--{BOUNDARY}\r\n".encode())
        disp = f'Content-Disposition: form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out.write(disp.encode() + b"\r\n")
        if filename is not None:
            out.write(b"Content-Type: application/octet-stream\r\n")
        out.write(b"\r\n")
        out.write(content)
        out.write(b"\r\n")
    out.write(f"--{BOUNDARY}--\r\n".encode())
    return out.getvalue()


def upload(dg, fields, content_type=None):
    body = multipart(fields)
    ctype = content_type or f"multipart/form-data; boundary={BOUNDARY}"
    return raw_request(dg, "POST", "/upload", body=body,
                       headers={"Content-Type": ctype, "Content-Length": str(len(body))})


def upload_file(dg, name, field="file"):
    content = (DATA_DIR / name).read_bytes()
    return upload(dg, [(field, name, content)])


def upload_ok(dg, name, field="file"):
    status, body, _ = upload_file(dg, name, field)
    assert status == 200, body
    data = as_json(body)
    assert data["ok"] is True
    ep = data["endpoint"]
    assert isinstance(ep, str) and ep.startswith("/datasets/") and len(ep) > len("/datasets/")
    return ep


def convert_ok(dg, file_server, name, **extra):
    params = {"source": f"{file_server}/{name}"}
    params.update(extra)
    status, data, _ = dg.get("/convert", params)
    assert status == 200, data
    assert data["ok"] is True
    return data["endpoint"]


def dataset(dg, endpoint, params=None):
    status, data, _ = dg.get(endpoint, params)
    assert status == 200, data
    assert data["ok"] is True
    return data


def export(dg, endpoint, params=None):
    return raw_request(dg, "GET", endpoint + "/export", params=params)


def export_rows(dg, endpoint, params=None):
    status, body, headers = export(dg, endpoint, params)
    assert status == 200, body
    rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"), newline="")))
    return [r for r in rows if r]


def assert_people(data):
    assert data["columns"] == PEOPLE_HEADER
    assert [r[:2] for r in data["rows"]] == PEOPLE_TEXT
    assert [r[2] for r in data["rows"]] == PEOPLE_AGES


# ---------------------------------------------------------------- export: headers

def test_export_content_type_is_csv(datagate, file_server):
    ep = convert_ok(datagate, file_server, "comma.csv")
    status, _, headers = export(datagate, ep)
    assert status == 200
    assert headers.get("Content-Type", "").split(";")[0].strip().lower() == "text/csv"


def test_export_content_disposition_attachment_with_dataset_id(datagate, file_server):
    ep = convert_ok(datagate, file_server, "comma.csv")
    ds_id = ep[len("/datasets/"):]
    status, _, headers = export(datagate, ep)
    assert status == 200
    disp = headers.get("Content-Disposition", "")
    assert disp.split(";")[0].strip().lower() == "attachment"
    assert f'filename="{ds_id}.csv"' in disp


# ---------------------------------------------------------------- export: body

def test_export_full_dataset_in_source_column_order(datagate, file_server):
    ep = convert_ok(datagate, file_server, "comma.csv")
    assert export_rows(datagate, ep) == [
        ["name", "age", "score"],
        ["Alice", "30", "88.5"],
        ["Bob", "25", "92.25"],
        ["Carol", "41", "70"],
    ]


def test_export_quotes_values_semantically(datagate, file_server):
    ep = convert_ok(datagate, file_server, "semicolon.csv")
    status, data, _ = datagate.get(ep)
    rows = export_rows(datagate, ep)
    assert rows[0] == data["columns"]
    assert len(rows) == 1 + len(data["rows"])


def test_export_applies_filter(datagate, file_server):
    ep = convert_ok(datagate, file_server, "filterable.csv")
    rows = export_rows(datagate, ep, [("city__exact", "Paris")])
    assert rows[0] == ["id", "name", "city", "price", "code"]
    assert [r[0] for r in rows[1:]] == ["1", "3"]
    assert rows[1] == ["1", "Alice", "Paris", "10", "A-1"]


def test_export_applies_sort(datagate, file_server):
    ep = convert_ok(datagate, file_server, "sortable.csv")
    rows = export_rows(datagate, ep, [("_sort", "name")])
    assert rows[0] == ["id", "grp", "name", "score"]
    names = [r[2] for r in rows[1:]]
    assert names == sorted(names)
    assert names[0] == "Ann"


def test_export_applies_sort_desc(datagate, file_server):
    ep = convert_ok(datagate, file_server, "sortable.csv")
    rows = export_rows(datagate, ep, [("_sort_desc", "id")])
    ids = [int(r[0]) for r in rows[1:]]
    assert ids == sorted(ids, reverse=True)


def test_export_applies_pagination(datagate, file_server):
    ep = convert_ok(datagate, file_server, "many.csv")
    params = [("_size", "5"), ("_offset", "10")]
    data = dataset(datagate, ep, params)
    rows = export_rows(datagate, ep, params)
    assert rows[0] == data["columns"]
    assert len(rows) == 6
    assert [r[0] for r in rows[1:]] == [str(r[0]) for r in data["rows"]]


def test_export_default_page_size(datagate, file_server):
    ep = convert_ok(datagate, file_server, "many.csv")
    rows = export_rows(datagate, ep)
    assert len(rows) == 1 + 100


def test_export_matches_dataset_filter_sort_paginate(datagate, file_server):
    ep = convert_ok(datagate, file_server, "filterable.csv")
    params = [("price__greater", "5"), ("_sort_desc", "price"), ("_size", "2"), ("_offset", "1")]
    data = dataset(datagate, ep, params)
    rows = export_rows(datagate, ep, params)
    assert rows[0] == data["columns"]
    assert [r[0] for r in rows[1:]] == [str(r[0]) for r in data["rows"]]
    assert len(rows) == 3


def test_export_offset_beyond_rows_gives_header_only(datagate, file_server):
    ep = convert_ok(datagate, file_server, "comma.csv")
    rows = export_rows(datagate, ep, [("_offset", "50")])
    assert rows == [["name", "age", "score"]]


def test_export_filter_without_matches_gives_header_only(datagate, file_server):
    ep = convert_ok(datagate, file_server, "filterable.csv")
    rows = export_rows(datagate, ep, [("city__exact", "Nowhere")])
    assert rows == [["id", "name", "city", "price", "code"]]


@pytest.mark.parametrize("params", [
    [("_shape", "objects")],
    [("_rowid", "hide")],
    [("_total", "hide")],
    [("_shape", "objects"), ("_rowid", "hide"), ("_total", "hide")],
])
def test_export_ignores_shape_rowid_total(datagate, file_server, params):
    ep = convert_ok(datagate, file_server, "comma.csv")
    assert export_rows(datagate, ep, params) == export_rows(datagate, ep)


# ---------------------------------------------------------------- export: errors

def test_export_unknown_dataset(datagate):
    status, body, _ = raw_request(datagate, "GET", "/datasets/doesnotexist000000000000/export")
    assert_error(status, body, 404)


@pytest.mark.parametrize("params", [
    [("_size", "0")],
    [("_offset", "-1")],
    [("_sort", "nope")],
    [("nope__exact", "x")],
    [("name__bogus", "x")],
    [("age__less", "abc")],
])
def test_export_invalid_parameters(datagate, file_server, params):
    ep = convert_ok(datagate, file_server, "comma.csv")
    status, body, _ = export(datagate, ep, params)
    assert_error(status, body, 400)


# ---------------------------------------------------------------- upload

@pytest.mark.parametrize("field", ["file", "attachment"])
def test_upload_csv(datagate, field):
    ep = upload_ok(datagate, "comma.csv", field)
    data = dataset(datagate, ep)
    assert data["columns"] == ["name", "age", "score"]
    assert data["rows"] == [["Alice", 30, 88.5], ["Bob", 25, 92.25], ["Carol", 41, 70]]


def test_upload_same_bytes_same_id(datagate):
    a = upload_ok(datagate, "sortable.csv")
    b = upload_ok(datagate, "sortable.csv")
    assert a == b


def test_upload_same_bytes_via_other_field_same_id(datagate):
    a = upload_ok(datagate, "filterable.csv", "file")
    b = upload_ok(datagate, "filterable.csv", "attachment")
    assert a == b


def test_upload_different_bytes_different_id(datagate):
    a = upload_ok(datagate, "comma.csv")
    b = upload_ok(datagate, "tab.csv")
    assert a != b


def test_upload_with_extra_text_field(datagate):
    content = (DATA_DIR / "comma.csv").read_bytes()
    status, body, _ = upload(datagate, [("note", None, b"hello"), ("file", "comma.csv", content)])
    assert status == 200, body
    data = dataset(datagate, as_json(body)["endpoint"])
    assert data["columns"] == ["name", "age", "score"]


def test_uploaded_dataset_supports_queries_and_export(datagate):
    ep = upload_ok(datagate, "filterable.csv")
    data = dataset(datagate, ep, [("city__exact", "Lyon")])
    assert [r[0] for r in data["rows"]] == [2, 6]
    rows = export_rows(datagate, ep, [("city__exact", "Lyon")])
    assert [r[0] for r in rows[1:]] == ["2", "6"]


def test_upload_non_multipart_json(datagate):
    body = json.dumps({"file": "a,b\n1,2\n"}).encode()
    status, resp, _ = raw_request(datagate, "POST", "/upload", body=body,
                                  headers={"Content-Type": "application/json"})
    assert_error(status, resp, 415)


def test_upload_non_multipart_urlencoded(datagate):
    body = b"file=a%2Cb%0A1%2C2%0A"
    status, resp, _ = raw_request(datagate, "POST", "/upload", body=body,
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert_error(status, resp, 415)


def test_upload_missing_file_field(datagate):
    status, body, _ = upload(datagate, [("other", "comma.csv", b"a,b\n1,2\n")])
    assert_error(status, body, 400)


def test_upload_only_text_fields(datagate):
    status, body, _ = upload(datagate, [("note", None, b"hello")])
    assert_error(status, body, 400)


def test_upload_malformed_multipart(datagate):
    body = b"this is not a multipart body at all"
    status, resp, _ = raw_request(
        datagate, "POST", "/upload", body=body,
        headers={"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"})
    assert_error(status, resp, 400)


def test_upload_multipart_without_boundary(datagate):
    body = multipart([("file", "comma.csv", b"a,b\n1,2\n")])
    status, resp, _ = raw_request(datagate, "POST", "/upload", body=body,
                                  headers={"Content-Type": "multipart/form-data"})
    assert_error(status, resp, 400)


def test_upload_unrecognized_format(datagate):
    status, body, _ = upload_file(datagate, "unknown.bin")
    assert_error(status, body, 400)


def test_upload_header_only_csv(datagate):
    status, body, _ = upload_file(datagate, "header_only.csv")
    assert_error(status, body, 400)


# ---------------------------------------------------------------- spreadsheets via upload

@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_upload_spreadsheet_first_sheet_only(datagate, name):
    ep = upload_ok(datagate, name)
    assert_people(dataset(datagate, ep))


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_upload_spreadsheet_same_bytes_same_id(datagate, name):
    assert upload_ok(datagate, name) == upload_ok(datagate, name)


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls"])
def test_upload_spreadsheet_first_sheet_not_tabular(datagate, name):
    status, body, _ = upload_file(datagate, name)
    assert_error(status, body, 400)


# ---------------------------------------------------------------- spreadsheets via convert

@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_first_sheet_only(datagate, file_server, name):
    ep = convert_ok(datagate, file_server, name)
    assert_people(dataset(datagate, ep))


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_ignores_charset(datagate, file_server, name):
    ep = convert_ok(datagate, file_server, name, charset="latin-1")
    assert_people(dataset(datagate, ep))


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls"])
def test_convert_spreadsheet_first_sheet_not_tabular(datagate, file_server, name):
    status, data, _ = datagate.get("/convert", {"source": f"{file_server}/{name}"})
    assert status == 400
    assert isinstance(data, dict) and data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


def test_convert_unrecognized_format(datagate, file_server):
    status, data, _ = datagate.get("/convert", {"source": f"{file_server}/unknown.bin"})
    assert status == 400
    assert isinstance(data, dict) and data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_spreadsheet_filter_and_sort(datagate, file_server, name):
    ep = convert_ok(datagate, file_server, name)
    data = dataset(datagate, ep, [("age__greater", "26"), ("_sort", "name")])
    assert [r[1] for r in data["rows"]] == ["Alice", "Carol"]


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_spreadsheet_export_preserves_column_order(datagate, file_server, name):
    ep = convert_ok(datagate, file_server, name)
    rows = export_rows(datagate, ep)
    assert rows[0] == PEOPLE_HEADER
    assert [r[:2] for r in rows[1:]] == PEOPLE_TEXT
    assert [float(r[2]) for r in rows[1:]] == PEOPLE_AGES
