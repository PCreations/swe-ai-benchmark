"""Acceptance tests: CSV export, multipart upload, and xls/xlsx ingestion."""
import csv
import http.client
import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import pytest

from _make_spreadsheets import (DATA_DIR, PEOPLE_HEADER, PEOPLE_ROWS,
                                header_only_sheets, make_xls, make_xlsx,
                                people_sheets)

BOUNDARY = "----datagateTestBoundary7d1f"
PNG_BYTES = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
             b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\x00IEND\xaeB`\x82")


# ---------------------------------------------------------------- helpers

def raw_request(client, method, path, params=None, body=None, headers=None):
    url = client.base + path
    if params is not None:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def as_json(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def assert_error(status, raw, expected_status):
    body = as_json(raw)
    assert status == expected_status, (status, raw)
    assert isinstance(body, dict), raw
    assert body.get("ok") is False, body
    assert isinstance(body.get("error"), str) and body["error"], body


def multipart(fields):
    """fields: list of (name, filename or None, bytes)."""
    parts = []
    for name, filename, content in fields:
        disp = 'form-data; name="%s"' % name
        if filename is not None:
            disp += '; filename="%s"' % filename
        head = "--%s\r\nContent-Disposition: %s\r\n" % (BOUNDARY, disp)
        if filename is not None:
            head += "Content-Type: application/octet-stream\r\n"
        parts.append(head.encode("utf-8") + b"\r\n" + content + b"\r\n")
    body = b"".join(parts) + ("--%s--\r\n" % BOUNDARY).encode("utf-8")
    return body, "multipart/form-data; boundary=%s" % BOUNDARY


def upload_raw(client, fields):
    body, ctype = multipart(fields)
    return raw_request(client, "POST", "/upload", body=body,
                       headers={"Content-Type": ctype})


def upload(client, content, filename="data.csv", field="file"):
    status, _, raw = upload_raw(client, [(field, filename, content)])
    body = as_json(raw)
    assert status == 200, (status, raw)
    assert body["ok"] is True, body
    assert set(body) == {"ok", "endpoint"}, body
    assert re.match(r"^/datasets/[^/?#]+$", body["endpoint"]), body
    return body["endpoint"]


def get_dataset(client, endpoint, params=None):
    status, _, body = client.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


def endpoint_for(client, source, charset=None):
    status, _, body = client.convert(source, charset)
    assert status == 200, body
    return body["endpoint"]


def export(client, endpoint, params=None):
    return raw_request(client, "GET", endpoint + "/export", params=params)


def export_rows(client, endpoint, params=None):
    status, headers, raw = export(client, endpoint, params)
    assert status == 200, (status, raw)
    text = raw.decode("utf-8").lstrip("\ufeff")
    return list(csv.reader(io.StringIO(text, newline="")))


SORTABLE_HEADER = ["name", "score", "city"]
SORTABLE = [
    ["carol", "20", "Oslo"],
    ["alice", "10", "Bergen"],
    ["dave", "10", "Oslo"],
    ["bob", "30", "Bergen"],
    ["eve", "20", "Trondheim"],
]


@pytest.fixture
def sortable(client, csv_base):
    return endpoint_for(client, csv_base + "/sortable.csv")


@pytest.fixture
def many(client, csv_base):
    return endpoint_for(client, csv_base + "/many.csv")


# ---------------------------------------------------------------- export

def test_export_headers(client, sortable):
    status, headers, raw = export(client, sortable)
    assert status == 200, raw
    ident = sortable[len("/datasets/"):]
    ctype = headers.get("Content-Type", "")
    assert ctype.split(";")[0].strip().lower() == "text/csv", ctype
    assert headers.get("Content-Disposition") == 'attachment; filename="%s.csv"' % ident


def test_export_full_dataset_source_order(client, sortable):
    assert export_rows(client, sortable) == [SORTABLE_HEADER] + SORTABLE


def test_export_applies_filter(client, sortable):
    rows = export_rows(client, sortable, {"score__exact": "10"})
    assert rows == [SORTABLE_HEADER, ["alice", "10", "Bergen"], ["dave", "10", "Oslo"]]


def test_export_applies_multiple_filters(client, sortable):
    rows = export_rows(client, sortable, {"city__exact": "Oslo", "score__greater": "15"})
    assert rows == [SORTABLE_HEADER, ["carol", "20", "Oslo"]]


def test_export_filter_no_match_still_has_header(client, sortable):
    rows = export_rows(client, sortable, {"name__exact": "nobody"})
    assert rows == [SORTABLE_HEADER]


def test_export_applies_sort(client, sortable):
    rows = export_rows(client, sortable, {"_sort": "name"})
    assert [r[0] for r in rows[1:]] == ["alice", "bob", "carol", "dave", "eve"]
    assert rows[0] == SORTABLE_HEADER


def test_export_applies_sort_desc_stable(client, sortable):
    rows = export_rows(client, sortable, {"_sort_desc": "score"})
    assert [r[0] for r in rows[1:]] == ["bob", "carol", "eve", "alice", "dave"]


def test_export_filter_then_sort_then_paginate(client, sortable):
    rows = export_rows(client, sortable, {"score__less": "25", "_sort": "name",
                                          "_size": "2", "_offset": "1"})
    # filter -> carol, alice, dave, eve; sort -> alice, carol, dave, eve;
    # paginate -> carol, dave
    assert rows == [SORTABLE_HEADER, ["carol", "20", "Oslo"], ["dave", "10", "Oslo"]]


def test_export_matches_dataset_rows(client, sortable):
    params = {"_sort_desc": "name", "_size": "3", "_offset": "1"}
    data = get_dataset(client, sortable, params)
    rows = export_rows(client, sortable, params)
    assert rows[0] == data["columns"]
    assert [r[0] for r in rows[1:]] == [r[0] for r in data["rows"]]


def test_export_default_page_size(client, many):
    rows = export_rows(client, many)
    assert len(rows) == 1 + 100
    assert rows[1] == ["1", "1"]
    assert rows[100] == ["100", "10000"]


def test_export_size_beyond_default(client, many):
    rows = export_rows(client, many, {"_size": "150", "_offset": "145"})
    assert rows[1:] == [[str(i), str(i * i)] for i in range(146, 151)]


@pytest.mark.parametrize("params", [
    {"_shape": "objects"},
    {"_rowid": "hide"},
    {"_total": "hide"},
    {"_shape": "objects", "_rowid": "hide", "_total": "hide"},
])
def test_export_ignores_shape_rowid_total(client, sortable, params):
    assert export_rows(client, sortable, params) == [SORTABLE_HEADER] + SORTABLE


def test_export_unknown_dataset_404(client):
    status, _, raw = export(client, "/datasets/doesnotexist0000")
    assert_error(status, raw, 404)


@pytest.mark.parametrize("params", [
    {"_size": "0"},
    {"_offset": "-1"},
    {"_sort": "nope"},
    {"nope__exact": "x"},
    {"score__bogus": "1"},
    {"score__less": "abc"},
])
def test_export_invalid_params_400(client, sortable, params):
    status, _, raw = export(client, sortable, params)
    assert_error(status, raw, 400)


def test_export_quotes_special_values(client):
    content = ('id,text\n1,"hello, world"\n2,"say ""hi"""\n3,"line1\nline2"\n'
               ).encode("utf-8")
    endpoint = upload(client, content, "quoted.csv")
    rows = export_rows(client, endpoint)
    assert rows == [["id", "text"], ["1", "hello, world"], ["2", 'say "hi"'],
                    ["3", "line1\nline2"]]


def test_export_preserves_unicode(client, csv_base):
    endpoint = endpoint_for(client, csv_base + "/utf8.csv")
    data = get_dataset(client, endpoint)
    rows = export_rows(client, endpoint)
    assert rows[0] == data["columns"]
    assert len(rows) - 1 == len(data["rows"])
    for exported, row in zip(rows[1:], data["rows"]):
        for cell, value in zip(exported, row):
            if isinstance(value, str):
                assert cell == value


# ---------------------------------------------------------------- upload

UPLOAD_CSV = b"city,pop\nOslo,700000\nBergen,285000\n"


def test_upload_csv_file_field(client):
    endpoint = upload(client, UPLOAD_CSV, "cities.csv", field="file")
    data = get_dataset(client, endpoint)
    assert data["columns"] == ["city", "pop"]
    assert data["rows"] == [["Oslo", 700000], ["Bergen", 285000]]


def test_upload_csv_attachment_field(client):
    content = b"k,v\na,1\nb,2\n"
    endpoint = upload(client, content, "kv.csv", field="attachment")
    data = get_dataset(client, endpoint)
    assert data["columns"] == ["k", "v"]
    assert data["rows"] == [["a", 1], ["b", 2]]


def test_upload_same_bytes_same_id(client):
    first = upload(client, UPLOAD_CSV, "cities.csv")
    second = upload(client, UPLOAD_CSV, "cities.csv")
    assert first == second


def test_upload_same_bytes_different_filename_same_id(client):
    first = upload(client, UPLOAD_CSV, "cities.csv")
    second = upload(client, UPLOAD_CSV, "renamed.csv", field="attachment")
    assert first == second


def test_upload_different_bytes_different_id(client):
    first = upload(client, b"a,b\n1,2\n", "x.csv")
    second = upload(client, b"a,b\n1,3\n", "x.csv")
    assert first != second
    assert get_dataset(client, first)["rows"] == [[1, 2]]
    assert get_dataset(client, second)["rows"] == [[1, 3]]


def test_upload_semicolon_csv(client):
    endpoint = upload(client, b"a;b;c\n1;2;3\n4;5;6\n", "semi.csv")
    data = get_dataset(client, endpoint)
    assert data["columns"] == ["a", "b", "c"]
    assert data["rows"] == [[1, 2, 3], [4, 5, 6]]


def test_uploaded_dataset_supports_queries(client):
    endpoint = upload(client, b"name,n\nx,3\ny,1\nz,2\n", "q.csv")
    data = get_dataset(client, endpoint, {"_sort": "n", "_shape": "objects"})
    assert data["rows"] == [{"rowid": 3, "name": "y", "n": 1},
                            {"rowid": 4, "name": "z", "n": 2},
                            {"rowid": 2, "name": "x", "n": 3}]
    assert data["total"] == 3


def test_upload_ignores_extra_fields(client):
    status, _, raw = upload_raw(client, [("note", None, b"hello"),
                                         ("file", "c.csv", b"p,q\n1,2\n")])
    assert status == 200, raw
    body = as_json(raw)
    assert body["ok"] is True
    assert get_dataset(client, body["endpoint"])["rows"] == [[1, 2]]


@pytest.mark.parametrize("ctype,body", [
    ("application/json", b'{"file": "a,b\\n1,2\\n"}'),
    ("text/csv", b"a,b\n1,2\n"),
    ("application/x-www-form-urlencoded", b"file=a%2Cb%0A1%2C2%0A"),
])
def test_upload_non_multipart_415(client, ctype, body):
    status, _, raw = raw_request(client, "POST", "/upload", body=body,
                                 headers={"Content-Type": ctype})
    assert_error(status, raw, 415)


def test_upload_without_content_type_415(client):
    # urllib would add a default form content type; use http.client.
    host, port = urllib.parse.urlsplit(client.base).netloc.split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=30)
    try:
        conn.putrequest("POST", "/upload")
        conn.putheader("Content-Length", "8")
        conn.endheaders()
        conn.send(b"a,b\n1,2\n")
        resp = conn.getresponse()
        status, raw = resp.status, resp.read()
    finally:
        conn.close()
    assert_error(status, raw, 415)


def test_upload_missing_file_field_400(client):
    status, _, raw = upload_raw(client, [("other", "data.csv", UPLOAD_CSV)])
    assert_error(status, raw, 400)


def test_upload_no_fields_400(client):
    body = ("--%s--\r\n" % BOUNDARY).encode("utf-8")
    status, _, raw = raw_request(client, "POST", "/upload", body=body, headers={
        "Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY})
    assert_error(status, raw, 400)


def test_upload_multipart_without_boundary_400(client):
    body, _ = multipart([("file", "data.csv", UPLOAD_CSV)])
    status, _, raw = raw_request(client, "POST", "/upload", body=body,
                                 headers={"Content-Type": "multipart/form-data"})
    assert_error(status, raw, 400)


def test_upload_malformed_multipart_body_400(client):
    body = b"this is not a multipart body at all"
    status, _, raw = raw_request(client, "POST", "/upload", body=body, headers={
        "Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY})
    assert_error(status, raw, 400)


def test_upload_empty_file_400(client):
    status, _, raw = upload_raw(client, [("file", "empty.csv", b"")])
    assert_error(status, raw, 400)


def test_upload_header_only_csv_400(client):
    status, _, raw = upload_raw(client, [("file", "h.csv", b"a,b,c\n")])
    assert_error(status, raw, 400)


def test_upload_unrecognized_binary_400(client):
    status, _, raw = upload_raw(client, [("file", "image.png", PNG_BYTES)])
    assert_error(status, raw, 400)


def test_upload_corrupt_xlsx_400(client):
    content = b"PK\x03\x04" + b"\x00garbage-not-a-real-zip" * 20
    status, _, raw = upload_raw(client, [("file", "broken.xlsx", content)])
    assert_error(status, raw, 400)


def test_upload_corrupt_xls_400(client):
    content = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00broken-ole" * 40
    status, _, raw = upload_raw(client, [("file", "broken.xls", content)])
    assert_error(status, raw, 400)


# ---------------------------------------------------------------- spreadsheets

def _assert_people(data):
    assert data["columns"] == PEOPLE_HEADER
    assert data["rows"] == PEOPLE_ROWS
    assert data["total"] == 3


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_upload_spreadsheet_first_sheet(client, filename):
    content = (DATA_DIR / filename).read_bytes()
    endpoint = upload(client, content, filename)
    _assert_people(get_dataset(client, endpoint))


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_upload_spreadsheet_attachment_field(client, filename):
    content = (DATA_DIR / filename).read_bytes()
    endpoint = upload(client, content, filename, field="attachment")
    _assert_people(get_dataset(client, endpoint))


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_upload_spreadsheet_same_bytes_same_id(client, filename):
    content = (DATA_DIR / filename).read_bytes()
    assert upload(client, content, filename) == upload(client, content, filename)


def test_fixture_bytes_match_generator():
    # Guards against fixture drift; the generator is deterministic.
    assert (DATA_DIR / "people.xlsx").read_bytes() == make_xlsx(people_sheets())
    assert (DATA_DIR / "people.xls").read_bytes() == make_xls(people_sheets())
    assert (DATA_DIR / "header_only.xlsx").read_bytes() == make_xlsx(header_only_sheets())
    assert (DATA_DIR / "header_only.xls").read_bytes() == make_xls(header_only_sheets())


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_first_sheet(client, csv_base, filename):
    endpoint = endpoint_for(client, csv_base + "/" + filename)
    _assert_people(get_dataset(client, endpoint))


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_ignores_charset(client, csv_base, filename):
    endpoint = endpoint_for(client, csv_base + "/" + filename, charset="latin-1")
    _assert_people(get_dataset(client, endpoint))


@pytest.mark.parametrize("filename", ["header_only.xlsx", "header_only.xls"])
def test_convert_spreadsheet_not_tabular_400(client, csv_base, filename):
    status, _, body = client.convert(csv_base + "/" + filename)
    assert status == 400, body
    assert body["ok"] is False and isinstance(body["error"], str) and body["error"]


@pytest.mark.parametrize("filename", ["header_only.xlsx", "header_only.xls"])
def test_upload_spreadsheet_not_tabular_400(client, filename):
    content = (DATA_DIR / filename).read_bytes()
    status, _, raw = upload_raw(client, [("file", filename, content)])
    assert_error(status, raw, 400)


def test_convert_unrecognized_binary_400(client, csv_base):
    status, _, body = client.convert(csv_base + "/image.png")
    assert status == 400, body
    assert body["ok"] is False and isinstance(body["error"], str) and body["error"]


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_spreadsheet_dataset_queries(client, csv_base, filename):
    endpoint = endpoint_for(client, csv_base + "/" + filename)
    data = get_dataset(client, endpoint, {"_sort_desc": "age", "_shape": "objects"})
    assert [r["name"] for r in data["rows"]] == ["carol", "alice", "bob"]
    assert list(data["rows"][0].keys()) == ["rowid"] + PEOPLE_HEADER
    data = get_dataset(client, endpoint, {"city__exact": "Bergen"})
    assert data["rows"] == [["bob", 25, "Bergen"]]


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_spreadsheet_export(client, csv_base, filename):
    endpoint = endpoint_for(client, csv_base + "/" + filename)
    rows = export_rows(client, endpoint)
    assert rows[0] == PEOPLE_HEADER
    assert [[r[0], r[2]] for r in rows[1:]] == [[r[0], r[2]] for r in PEOPLE_ROWS]
    assert [float(r[1]) for r in rows[1:]] == [30.0, 25.0, 41.0]
