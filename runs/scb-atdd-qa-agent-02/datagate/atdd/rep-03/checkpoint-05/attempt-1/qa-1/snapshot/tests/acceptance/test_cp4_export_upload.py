"""Checkpoint 4: CSV export, file upload, and .xls/.xlsx ingestion."""
import csv
import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import pytest

import sheetgen
from conftest import FILES
from test_datagate import assert_error, convert_ok

MAIN_COLUMNS = ["name", "score", "city"]
MAIN_ROWS = [["Alice", 30, "Portland"], ["Bob", 25.5, "Seattle"], ["Zoë", "n/a", "Köln"]]


# ---------------------------------------------------------------- helpers

def raw_request(dg, path, params=None, method="GET", headers=None, body=None):
    url = dg.base + path
    if params is not None:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def as_json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def export(dg, endpoint, params=None):
    status, hdrs, body = raw_request(dg, endpoint + "/export", params)
    assert status == 200, (status, body[:500])
    ctype = hdrs.get("Content-Type", "")
    assert ctype.split(";")[0].strip().lower() == "text/csv", ctype
    ds_id = endpoint.rsplit("/", 1)[1]
    disp = hdrs.get("Content-Disposition", "")
    assert re.fullmatch(r'attachment;\s*filename="%s\.csv"' % re.escape(ds_id), disp.strip()), disp
    text = body.decode("utf-8")
    if text.startswith("﻿"):
        text = text[1:]
    return list(csv.reader(io.StringIO(text, newline="")))


def export_error(dg, endpoint, params, expected):
    status, _, body = raw_request(dg, endpoint + "/export", params)
    assert_error(status, as_json(body), expected)


BOUNDARY = "----datagateTestBoundary7MA4YWxkTrZu0gW"


def multipart(parts, boundary=BOUNDARY):
    """parts: list of (field, filename or None, bytes)."""
    out = b""
    for field, filename, content in parts:
        out += f"--{boundary}\r\n".encode()
        disp = f'Content-Disposition: form-data; name="{field}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out += disp.encode() + b"\r\n"
        if filename is not None:
            out += b"Content-Type: application/octet-stream\r\n"
        out += b"\r\n" + content + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return out


def upload_raw(dg, parts, content_type=None):
    body = multipart(parts)
    headers = {"Content-Type": content_type or f"multipart/form-data; boundary={BOUNDARY}"}
    status, _, resp = raw_request(dg, "/upload", method="POST", headers=headers, body=body)
    return status, as_json(resp)


def upload_ok(dg, content, filename="data.csv", field="file"):
    status, data = upload_raw(dg, [(field, filename, content)])
    assert status == 200, (status, data)
    assert data["ok"] is True
    assert re.fullmatch(r"/datasets/[^/?#]+", data["endpoint"]), data
    return data["endpoint"]


def fetch(dg, endpoint, params=None):
    status, _, data = dg.request(endpoint, params)
    assert status == 200, (status, data)
    assert data["ok"] is True
    return data


# ---------------------------------------------------------------- export

@pytest.fixture
def people(dg, files_base):
    return convert_ok(dg, files_base + "/people.csv")


PEOPLE_HEADER = ["name", "age", "city"]
PEOPLE = [
    ["Alice", "30", "Portland"],
    ["Bob", "25", "Seattle"],
    ["Charlie", "35", "Portland"],
    ["Diana", "25", "Austin"],
    ["Eve", "30", "Seattle"],
]


def test_export_full_dataset(dg, people):
    assert export(dg, people) == [PEOPLE_HEADER] + PEOPLE


def test_export_headers_content_type_and_disposition(dg, people):
    status, hdrs, _ = raw_request(dg, people + "/export")
    assert status == 200
    assert hdrs["Content-Type"].split(";")[0].strip() == "text/csv"
    ds_id = people.rsplit("/", 1)[1]
    assert hdrs["Content-Disposition"] == f'attachment; filename="{ds_id}.csv"'


def test_export_source_column_order(dg, files_base):
    ep = convert_ok(dg, files_base + "/order.csv")
    rows = export(dg, ep)
    assert rows[0] == ["zeta", "alpha", "mid"]
    assert rows[1:] == [["z1", "a1", "m1"], ["z2", "a2", "m2"], ["z3", "a3", "m3"]]


def test_export_applies_filters(dg, people):
    rows = export(dg, people, [("city__exact", "Portland")])
    assert rows == [PEOPLE_HEADER, PEOPLE[0], PEOPLE[2]]


def test_export_applies_sort(dg, people):
    rows = export(dg, people, [("_sort_desc", "age")])
    assert rows[0] == PEOPLE_HEADER
    assert [r[0] for r in rows[1:]] == ["Charlie", "Alice", "Eve", "Bob", "Diana"]


def test_export_applies_pagination(dg, people):
    rows = export(dg, people, [("_size", "2"), ("_offset", "1")])
    assert rows == [PEOPLE_HEADER, PEOPLE[1], PEOPLE[2]]


def test_export_filter_then_sort_then_paginate(dg, people):
    params = [("age__less", "33"), ("_sort", "name"), ("_size", "2"), ("_offset", "1")]
    rows = export(dg, people, params)
    # age<33: Alice, Bob, Diana, Eve -> sorted by name -> offset 1, size 2
    assert rows == [PEOPLE_HEADER, PEOPLE[1], PEOPLE[3]]


def test_export_matches_json_rows(dg, people):
    params = [("city__contains", "e"), ("_sort", "age")]
    data = fetch(dg, people, params)
    rows = export(dg, people, params)
    assert rows[0] == data["columns"]
    assert [r[0] for r in rows[1:]] == [r[0] for r in data["rows"]]


def test_export_default_page_size(dg, files_base):
    ep = convert_ok(dg, files_base + "/many.csv")
    rows = export(dg, ep)
    assert rows[0] == ["n", "label"]
    assert len(rows) == 101
    assert rows[1] == ["1", "item1"]
    assert rows[100] == ["100", "item100"]


def test_export_empty_result_has_header(dg, people):
    rows = export(dg, people, [("name__exact", "Nobody")])
    assert rows == [PEOPLE_HEADER]


def test_export_ignores_shape_rowid_total(dg, people):
    base = export(dg, people)
    params = [("_shape", "objects"), ("_rowid", "hide"), ("_total", "hide")]
    assert export(dg, people, params) == base
    assert export(dg, people, [("_shape", "lists")]) == base


def test_export_quoting_roundtrip(dg, files_base):
    ep = convert_ok(dg, files_base + "/quoted.csv")
    rows = export(dg, ep)
    assert rows == [["name", "comment"], ["Smith, John", 'said "hi"'], ["plain", "text"]]


def test_export_unicode(dg, files_base):
    ep = convert_ok(dg, files_base + "/utf8.csv")
    rows = export(dg, ep)
    assert rows == [["name", "city"], ["José", "Zürich"], ["Renée", "Köln"]]


def test_export_empty_cell(dg, files_base):
    ep = convert_ok(dg, files_base + "/filter.csv")
    rows = export(dg, ep, [("name__exact", "Eve")])
    assert rows == [["name", "age", "city", "note"], ["Eve", "", "Seattle", "water"]]


def test_export_unknown_dataset_404(dg):
    export_error(dg, "/datasets/doesnotexist0000", None, 404)


def test_export_invalid_filter_400(dg, people):
    export_error(dg, people, [("nosuch__exact", "x")], 400)
    export_error(dg, people, [("age__bogus", "1")], 400)
    export_error(dg, people, [("age__less", "abc")], 400)


def test_export_invalid_controls_400(dg, people):
    export_error(dg, people, [("_size", "0")], 400)
    export_error(dg, people, [("_sort", "nosuch")], 400)


def test_export_does_not_break_dataset_endpoint(dg, people):
    export(dg, people)
    data = fetch(dg, people)
    assert data["columns"] == PEOPLE_HEADER
    assert data["total"] == 5


# ---------------------------------------------------------------- upload

CSV_BYTES = b"name,age,score\nalice,30,1.5\nbob,25,2.75\n"


def test_upload_csv_with_file_field(dg):
    ep = upload_ok(dg, CSV_BYTES, field="file")
    data = fetch(dg, ep)
    assert data["columns"] == ["name", "age", "score"]
    assert data["rows"] == [["alice", 30, 1.5], ["bob", 25, 2.75]]


def test_upload_csv_with_attachment_field(dg):
    content = b"k;v\none;1\ntwo;2\n"
    ep = upload_ok(dg, content, filename="semi.csv", field="attachment")
    data = fetch(dg, ep)
    assert data["columns"] == ["k", "v"]
    assert data["rows"] == [["one", 1], ["two", 2]]


def test_upload_same_bytes_same_id(dg):
    content = b"a,b\n1,2\n3,4\n"
    ep1 = upload_ok(dg, content, filename="same.csv")
    ep2 = upload_ok(dg, content, filename="same.csv")
    assert ep1 == ep2


def test_upload_same_bytes_same_id_across_fields(dg):
    content = b"c,d\n5,6\n"
    ep1 = upload_ok(dg, content, filename="x.csv", field="file")
    ep2 = upload_ok(dg, content, filename="x.csv", field="attachment")
    assert ep1 == ep2


def test_upload_different_bytes_different_id(dg):
    ep1 = upload_ok(dg, b"a,b\n1,2\n", filename="d.csv")
    ep2 = upload_ok(dg, b"a,b\n1,3\n", filename="d.csv")
    assert ep1 != ep2
    assert fetch(dg, ep1)["rows"] == [[1, 2]]
    assert fetch(dg, ep2)["rows"] == [[1, 3]]


def test_upload_with_extra_fields(dg):
    status, data = upload_raw(dg, [("note", None, b"hello"), ("file", "e.csv", b"p,q\nr,s\n")])
    assert status == 200, (status, data)
    assert fetch(dg, data["endpoint"])["rows"] == [["r", "s"]]


def test_uploaded_dataset_supports_queries_and_export(dg):
    ep = upload_ok(dg, FILES["/people.csv"], filename="people.csv")
    data = fetch(dg, ep, [("city__exact", "Seattle"), ("_shape", "objects")])
    assert [r["name"] for r in data["rows"]] == ["Bob", "Eve"]
    assert data["rows"][0]["rowid"] == 3
    rows = export(dg, ep, [("_sort", "name"), ("_size", "1")])
    assert rows == [PEOPLE_HEADER, PEOPLE[0]]


def test_upload_utf8_csv(dg):
    ep = upload_ok(dg, FILES["/utf8.csv"], filename="utf8.csv")
    assert fetch(dg, ep)["rows"] == [["José", "Zürich"], ["Renée", "Köln"]]


def test_upload_non_multipart_415(dg):
    for ctype in ("application/json", "text/csv", "application/x-www-form-urlencoded"):
        status, _, body = raw_request(dg, "/upload", method="POST",
                                      headers={"Content-Type": ctype}, body=b"name,age\na,1\n")
        assert_error(status, as_json(body), 415)


def test_upload_without_content_type_415(dg):
    status, _, body = raw_request(dg, "/upload", method="POST", body=b"a,b\n1,2\n",
                                  headers={"Content-Type": ""})
    assert_error(status, as_json(body), 415)


def test_upload_missing_file_field_400(dg):
    status, data = upload_raw(dg, [("other", "x.csv", CSV_BYTES)])
    assert_error(status, data, 400)


def test_upload_only_plain_fields_400(dg):
    status, data = upload_raw(dg, [("name", None, b"value")])
    assert_error(status, data, 400)


def test_upload_multipart_without_boundary_400(dg):
    status, _, body = raw_request(dg, "/upload", method="POST",
                                  headers={"Content-Type": "multipart/form-data"},
                                  body=multipart([("file", "a.csv", CSV_BYTES)]))
    assert_error(status, as_json(body), 400)


def test_upload_malformed_multipart_body_400(dg):
    status, _, body = raw_request(dg, "/upload", method="POST",
                                  headers={"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"},
                                  body=b"this is not a multipart body at all")
    assert_error(status, as_json(body), 400)


def test_upload_non_tabular_400(dg):
    status, data = upload_raw(dg, [("file", "h.csv", b"a,b,c\n")])
    assert_error(status, data, 400)


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("path", ["/book.xlsx", "/book.xls"])
def test_convert_spreadsheet_first_sheet(dg, files_base, path):
    ep = convert_ok(dg, files_base + path)
    data = fetch(dg, ep)
    assert data["columns"] == MAIN_COLUMNS
    assert data["rows"] == MAIN_ROWS
    assert data["total"] == 3


@pytest.mark.parametrize("path", ["/book.xlsx", "/book.xls"])
def test_upload_spreadsheet_first_sheet(dg, path):
    ep = upload_ok(dg, FILES[path], filename="book" + path[path.rindex("."):])
    data = fetch(dg, ep)
    assert data["columns"] == MAIN_COLUMNS
    assert data["rows"] == MAIN_ROWS


@pytest.mark.parametrize("path", ["/book.xlsx", "/book.xls"])
def test_spreadsheet_upload_same_bytes_same_id(dg, path):
    name = "book" + path[path.rindex("."):]
    assert upload_ok(dg, FILES[path], filename=name) == upload_ok(dg, FILES[path], filename=name)


@pytest.mark.parametrize("path", ["/book.xlsx", "/book.xls"])
def test_spreadsheet_supports_filter_sort_export(dg, files_base, path):
    ep = convert_ok(dg, files_base + path)
    data = fetch(dg, ep, [("score__greater", "26"), ("_shape", "objects")])
    assert [r["name"] for r in data["rows"]] == ["Alice"]
    data = fetch(dg, ep, [("_sort_desc", "city"), ("_shape", "objects")])
    assert [r["name"] for r in data["rows"]] == ["Bob", "Alice", "Zoë"]
    rows = export(dg, ep, [("_sort", "city")])
    assert rows[0] == MAIN_COLUMNS
    assert [(r[0], r[2]) for r in rows[1:]] == [("Zoë", "Köln"), ("Alice", "Portland"),
                                                ("Bob", "Seattle")]


@pytest.mark.parametrize("path", ["/book.xlsx", "/book.xls"])
def test_spreadsheet_charset_ignored(dg, files_base, path):
    ep = convert_ok(dg, files_base + path, charset="utf-16")
    data = fetch(dg, ep)
    assert data["columns"] == MAIN_COLUMNS
    assert data["rows"] == MAIN_ROWS


@pytest.mark.parametrize("path", ["/badfirst.xlsx", "/badfirst.xls"])
def test_spreadsheet_first_sheet_not_tabular_convert_400(dg, files_base, path):
    status, _, data = dg.convert({"source": files_base + path})
    assert_error(status, data, 400)


@pytest.mark.parametrize("path", ["/badfirst.xlsx", "/badfirst.xls"])
def test_spreadsheet_first_sheet_not_tabular_upload_400(dg, path):
    status, data = upload_raw(dg, [("file", "bad" + path[path.rindex("."):], FILES[path])])
    assert_error(status, data, 400)


@pytest.mark.parametrize("path", ["/corrupt.xlsx", "/corrupt.xls"])
def test_corrupt_spreadsheet_convert_400(dg, files_base, path):
    status, _, data = dg.convert({"source": files_base + path})
    assert_error(status, data, 400)


@pytest.mark.parametrize("path", ["/corrupt.xlsx", "/corrupt.xls"])
def test_corrupt_spreadsheet_upload_400(dg, path):
    status, data = upload_raw(dg, [("file", "c" + path[path.rindex("."):], FILES[path])])
    assert_error(status, data, 400)


def test_unrecognized_binary_format_upload_400(dg):
    blob = bytes(range(256)) * 8
    status, data = upload_raw(dg, [("file", "blob.bin", blob)])
    assert_error(status, data, 400)


def test_spreadsheet_fixtures_are_deterministic():
    assert sheetgen.fixtures() == sheetgen.fixtures()
