"""Acceptance tests for checkpoint 4: CSV export, file upload, xls/xlsx ingestion."""

import csv
import io
import urllib.error
import urllib.parse
import urllib.request

import pytest

import spreadsheets
from conftest import HTTP_TIMEOUT, SOURCES, Response, http_get
from test_datagate import assert_error, ingest

PEOPLE_HEADER = ["name", "score", "city"]
PEOPLE = [
    ["Dave", "30", "Paris"],
    ["Bob", "9", "Lyon"],
    ["Eve", "20", "Nice"],
    ["Alice", "20", "Lyon"],
    ["Carl", "9", "Paris"],
]
BOOK_COLUMNS = ["zeta", "alpha", "qty", "ville"]
BOOK_ROWS = [
    ["z1", "a1", 3, "Besançon"],
    ["z2", "a2", 10, "Orléans"],
    ["z3", "a3", 7, "Köln"],
]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def http_post(url, body, content_type=None):
    headers = {}
    if content_type is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return Response(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        finally:
            e.close()
        return Response(e.code, e.headers, raw)


BOUNDARY = "----datagateTestBoundary7MA4YWxkTrZu0gW"


def multipart(fields):
    """fields: list of (name, filename-or-None, bytes)."""
    out = io.BytesIO()
    for name, filename, data in fields:
        out.write(f"--{BOUNDARY}\r\n".encode())
        disp = f'Content-Disposition: form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out.write(disp.encode() + b"\r\n")
        if filename is not None:
            out.write(b"Content-Type: application/octet-stream\r\n")
        out.write(b"\r\n")
        out.write(data)
        out.write(b"\r\n")
    out.write(f"--{BOUNDARY}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={BOUNDARY}"


def upload(datagate, data, filename="data.csv", field="file"):
    body, ctype = multipart([(field, filename, data)])
    return http_post(datagate.base + "/upload", body, ctype)


def upload_ok(datagate, data, filename="data.csv", field="file"):
    resp = upload(datagate, data, filename, field)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    endpoint = body["endpoint"]
    assert isinstance(endpoint, str) and endpoint.startswith("/datasets/")
    assert len(endpoint) > len("/datasets/")
    return endpoint


def fetch_json(datagate, endpoint, query=""):
    resp = http_get(datagate.base + endpoint + (f"?{query}" if query else ""))
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    return body


def export(datagate, endpoint, query=""):
    return http_get(datagate.base + endpoint + "/export" + (f"?{query}" if query else ""))


def export_rows(datagate, endpoint, query=""):
    resp = export(datagate, endpoint, query)
    assert resp.status == 200, resp.raw
    text = resp.raw.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text, newline="")))


def cell_str(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def assert_book(body):
    assert body["columns"] == BOOK_COLUMNS
    assert len(body["rows"]) == len(BOOK_ROWS)
    for got, want in zip(body["rows"], BOOK_ROWS):
        assert [cell_str(v) for v in got] == [cell_str(v) for v in want]
    # numeric cells stay numeric
    assert [r[2] for r in body["rows"]] == [3, 10, 7]


@pytest.fixture
def people(datagate, source_base):
    return ingest(datagate, f"{source_base}/people.csv")


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

def test_export_headers(datagate, people):
    resp = export(datagate, people)
    assert resp.status == 200, resp.raw
    ctype = resp.headers.get("Content-Type", "")
    assert ctype.split(";")[0].strip().lower() == "text/csv"
    ds_id = people[len("/datasets/"):]
    disp = resp.headers.get("Content-Disposition", "")
    assert disp == f'attachment; filename="{ds_id}.csv"'


def test_export_full_dataset(datagate, people):
    rows = export_rows(datagate, people)
    assert rows == [PEOPLE_HEADER] + PEOPLE


def test_export_source_column_order(datagate, source_base):
    ep = ingest(datagate, f"{source_base}/order.csv")
    rows = export_rows(datagate, ep)
    assert rows == [["zeta", "alpha", "mid"], ["z1", "a1", "m1"],
                    ["z2", "a2", "m2"], ["z3", "a3", "m3"]]


def test_export_quotes_special_values(datagate, source_base):
    ep = ingest(datagate, f"{source_base}/quoted.csv")
    rows = export_rows(datagate, ep)
    assert rows == [["name", "note"], ["Smith, John", 'said "hi"'], ["Jane", "plain"]]


def test_export_utf8(datagate, source_base):
    ep = ingest(datagate, f"{source_base}/utf8.csv")
    rows = export_rows(datagate, ep)
    assert rows == [["nom", "ville"], ["René", "Besançon"], ["Zoë", "Orléans"],
                    ["Jürgen", "Köln"]]


def test_export_applies_filter(datagate, people):
    rows = export_rows(datagate, people, "city__exact=Lyon")
    assert rows == [PEOPLE_HEADER, ["Bob", "9", "Lyon"], ["Alice", "20", "Lyon"]]


def test_export_filter_no_match_has_header_only(datagate, people):
    rows = export_rows(datagate, people, "city__exact=Nowhere")
    assert rows == [PEOPLE_HEADER]


def test_export_applies_sort(datagate, people):
    rows = export_rows(datagate, people, "_sort=name")
    assert [r[0] for r in rows[1:]] == ["Alice", "Bob", "Carl", "Dave", "Eve"]
    rows = export_rows(datagate, people, "_sort_desc=name")
    assert [r[0] for r in rows[1:]] == ["Eve", "Dave", "Carl", "Bob", "Alice"]


def test_export_applies_pagination(datagate, people):
    rows = export_rows(datagate, people, "_size=2&_offset=1")
    assert rows == [PEOPLE_HEADER, PEOPLE[1], PEOPLE[2]]


def test_export_filter_then_sort_then_paginate(datagate, source_base):
    ep = ingest(datagate, f"{source_base}/filter.csv")
    q = "city__exact=Lyon&_sort=name&_size=2&_offset=1"
    rows = export_rows(datagate, ep, q)
    assert rows[0] == ["name", "score", "city", "tag"]
    assert [r[0] for r in rows[1:]] == ["Bob", "Bobby"]
    body = fetch_json(datagate, ep, q)
    assert [[cell_str(v) for v in r] for r in body["rows"]] == rows[1:]


def test_export_default_page_size_matches_json(datagate, source_base):
    ep = ingest(datagate, f"{source_base}/rows150.csv")
    body = fetch_json(datagate, ep)
    rows = export_rows(datagate, ep)
    assert rows[0] == ["id", "label"]
    assert rows[1:] == [[cell_str(v) for v in r] for r in body["rows"]]
    rows = export_rows(datagate, ep, "_offset=140")
    assert [r[0] for r in rows[1:]] == [str(i) for i in range(141, 151)]


@pytest.mark.parametrize("query", [
    "_shape=objects",
    "_rowid=hide",
    "_total=hide",
    "_shape=objects&_rowid=hide&_total=hide",
])
def test_export_ignores_shape_rowid_total(datagate, people, query):
    rows = export_rows(datagate, people, query)
    assert rows == [PEOPLE_HEADER] + PEOPLE


def test_export_unknown_dataset_404(datagate):
    assert_error(export(datagate, "/datasets/doesnotexist0000"), 404)


@pytest.mark.parametrize("query", ["_size=0", "_offset=-1", "_sort=nope",
                                   "nope__exact=1", "name__bogus=1"])
def test_export_invalid_params_400(datagate, people, query):
    assert_error(export(datagate, people, query), 400)


# --------------------------------------------------------------------------
# Upload
# --------------------------------------------------------------------------

def test_upload_csv_file_field(datagate):
    ep = upload_ok(datagate, b"name,age,city\nAlice,30,Paris\nBob,25,Lyon\n")
    body = fetch_json(datagate, ep)
    assert body["columns"] == ["name", "age", "city"]
    assert body["rows"] == [["Alice", 30, "Paris"], ["Bob", 25, "Lyon"]]


def test_upload_csv_attachment_field(datagate):
    ep = upload_ok(datagate, b"k;v\nx;1\ny;2\n", field="attachment")
    body = fetch_json(datagate, ep)
    assert body["columns"] == ["k", "v"]
    assert body["rows"] == [["x", 1], ["y", 2]]


def test_upload_utf8_csv(datagate):
    ep = upload_ok(datagate, SOURCES["/utf8.csv"], filename="villes.csv")
    body = fetch_json(datagate, ep)
    assert body["rows"] == [["René", "Besançon"], ["Zoë", "Orléans"], ["Jürgen", "Köln"]]


def test_upload_same_bytes_same_id(datagate):
    data = b"u,v\nsame1,1\nsame2,2\n"
    ep1 = upload_ok(datagate, data)
    ep2 = upload_ok(datagate, data)
    ep3 = upload_ok(datagate, data, filename="renamed.csv", field="attachment")
    assert ep1 == ep2 == ep3


def test_upload_different_bytes_different_id(datagate):
    ep1 = upload_ok(datagate, b"u,v\ndiff1,1\n")
    ep2 = upload_ok(datagate, b"u,v\ndiff2,2\n")
    assert ep1 != ep2
    assert fetch_json(datagate, ep1)["rows"] == [["diff1", 1]]
    assert fetch_json(datagate, ep2)["rows"] == [["diff2", 2]]


def test_upload_with_other_fields_present(datagate):
    body, ctype = multipart([
        ("note", None, b"hello"),
        ("file", "data.csv", b"p,q\nextra,5\n"),
    ])
    resp = http_post(datagate.base + "/upload", body, ctype)
    assert resp.status == 200, resp.raw
    ep = resp.json()["endpoint"]
    assert fetch_json(datagate, ep)["rows"] == [["extra", 5]]


def test_uploaded_dataset_supports_controls_and_export(datagate):
    ep = upload_ok(datagate, SOURCES["/people.csv"], filename="people.csv")
    body = fetch_json(datagate, ep, "_sort=name&_size=2")
    assert [r[0] for r in body["rows"]] == ["Alice", "Bob"]
    rows = export_rows(datagate, ep, "city__exact=Paris")
    assert rows == [PEOPLE_HEADER, ["Dave", "30", "Paris"], ["Carl", "9", "Paris"]]


@pytest.mark.parametrize("ctype,body", [
    ("application/json", b'{"file": "a,b\\n1,2\\n"}'),
    ("application/x-www-form-urlencoded", b"file=a%2Cb%0A1%2C2%0A"),
    ("text/csv", b"a,b\n1,2\n"),
])
def test_upload_non_multipart_415(datagate, ctype, body):
    assert_error(http_post(datagate.base + "/upload", body, ctype), 415)


def test_upload_missing_file_field_400(datagate):
    body, ctype = multipart([("document", "data.csv", b"a,b\n1,2\n")])
    assert_error(http_post(datagate.base + "/upload", body, ctype), 400)


def test_upload_no_parts_400(datagate):
    body = f"--{BOUNDARY}--\r\n".encode()
    ctype = f"multipart/form-data; boundary={BOUNDARY}"
    assert_error(http_post(datagate.base + "/upload", body, ctype), 400)


def test_upload_malformed_multipart_missing_boundary_400(datagate):
    body, _ = multipart([("file", "data.csv", b"a,b\n1,2\n")])
    assert_error(http_post(datagate.base + "/upload", body, "multipart/form-data"), 400)


def test_upload_malformed_multipart_garbage_body_400(datagate):
    ctype = f"multipart/form-data; boundary={BOUNDARY}"
    assert_error(http_post(datagate.base + "/upload", b"this is not multipart at all", ctype),
                 400)


@pytest.mark.parametrize("data,filename", [
    (SOURCES["/binary.bin"], "image.png"),
    (spreadsheets.PLAIN_ZIP, "archive.xlsx"),
    (b"", "empty.csv"),
    (b"a,b,c\n", "header_only.csv"),
])
def test_upload_unsupported_or_untabular_400(datagate, data, filename):
    assert_error(upload(datagate, data, filename), 400)


# --------------------------------------------------------------------------
# Spreadsheet ingestion
# --------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["book.xlsx", "book.xls"])
def test_convert_spreadsheet_first_sheet(datagate, source_base, name):
    ep = ingest(datagate, f"{source_base}/{name}")
    assert_book(fetch_json(datagate, ep))


@pytest.mark.parametrize("name", ["book.xlsx", "book.xls"])
def test_convert_spreadsheet_ignores_charset(datagate, source_base, name):
    ep = ingest(datagate, f"{source_base}/{name}", charset="latin-1")
    assert_book(fetch_json(datagate, ep))


@pytest.mark.parametrize("data,filename", [
    (spreadsheets.XLSX_BOOK, "book.xlsx"),
    (spreadsheets.XLS_BOOK, "book.xls"),
])
def test_upload_spreadsheet_first_sheet(datagate, data, filename):
    ep = upload_ok(datagate, data, filename)
    assert_book(fetch_json(datagate, ep))


@pytest.mark.parametrize("data,filename", [
    (spreadsheets.XLSX_BOOK, "book.xlsx"),
    (spreadsheets.XLS_BOOK, "book.xls"),
])
def test_upload_spreadsheet_same_bytes_same_id(datagate, data, filename):
    assert upload_ok(datagate, data, filename) == upload_ok(datagate, data, filename)


def test_xlsx_and_xls_get_distinct_ids(datagate):
    a = upload_ok(datagate, spreadsheets.XLSX_BOOK, "book.xlsx")
    b = upload_ok(datagate, spreadsheets.XLS_BOOK, "book.xls")
    assert a != b


@pytest.mark.parametrize("name", ["book.xlsx", "book.xls"])
def test_spreadsheet_filter_sort_export(datagate, source_base, name):
    ep = ingest(datagate, f"{source_base}/{name}")
    body = fetch_json(datagate, ep, "_sort_desc=qty")
    assert [r[0] for r in body["rows"]] == ["z2", "z3", "z1"]
    body = fetch_json(datagate, ep, "qty__greater=5")
    assert [r[0] for r in body["rows"]] == ["z2", "z3"]
    rows = export_rows(datagate, ep)
    assert rows[0] == BOOK_COLUMNS
    assert rows[1:] == [[cell_str(v) for v in r] for r in BOOK_ROWS]


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls",
                                  "empty_first.xlsx", "empty_first.xls",
                                  "notasheet.xlsx"])
def test_convert_untabular_first_sheet_400(datagate, source_base, name):
    assert_error(http_get(datagate.base + "/convert?" + urllib.parse.urlencode(
        {"source": f"{source_base}/{name}"})), 400)


@pytest.mark.parametrize("data,filename", [
    (spreadsheets.XLSX_HEADER_ONLY, "h.xlsx"),
    (spreadsheets.XLS_HEADER_ONLY, "h.xls"),
    (spreadsheets.XLSX_EMPTY_FIRST, "e.xlsx"),
    (spreadsheets.XLS_EMPTY_FIRST, "e.xls"),
])
def test_upload_untabular_first_sheet_400(datagate, data, filename):
    assert_error(upload(datagate, data, filename), 400)
