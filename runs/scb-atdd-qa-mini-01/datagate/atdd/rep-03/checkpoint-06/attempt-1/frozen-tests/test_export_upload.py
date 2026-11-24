"""Acceptance tests: CSV export, file upload, and multi-format (xls/xlsx) ingestion."""
import csv
import io
import re
import urllib.error
import urllib.parse
import urllib.request

import pytest

from conftest import DATA_DIR, Response
from test_datagate import assert_error, ingest

SORTABLE_COLUMNS = ["id", "name", "score"]
SORTABLE = [
    [1, "Carol", 20],
    [2, "Alice", 10],
    [3, "Bob", 20],
    [4, "Dave", 5],
    [5, "Eve", 10],
]
# The spreadsheet fixtures (sheet.xlsx / sheet.xls) hold the same table as
# sortable.csv in their FIRST worksheet; a second worksheet holds unrelated data.
SECOND_SHEET_COLUMNS = ["zzz", "yyy"]


# ---------------------------------------------------------------- helpers

def http_request(url, method="GET", data=None, headers=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return Response(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, e.headers, e.read())


BOUNDARY = "----datagateTestBoundary7MA4YWxkTrZu0gW"


def multipart_body(fields, boundary=BOUNDARY):
    """fields: list of (name, filename-or-None, bytes, content_type-or-None)."""
    out = io.BytesIO()
    for name, filename, content, ctype in fields:
        out.write(("--%s\r\n" % boundary).encode())
        disp = 'Content-Disposition: form-data; name="%s"' % name
        if filename is not None:
            disp += '; filename="%s"' % filename
        out.write((disp + "\r\n").encode())
        if ctype:
            out.write(("Content-Type: %s\r\n" % ctype).encode())
        out.write(b"\r\n")
        out.write(content)
        out.write(b"\r\n")
    out.write(("--%s--\r\n" % boundary).encode())
    return out.getvalue()


@pytest.fixture
def upload(base_url):
    def _upload(content, filename="data.csv", field="file", ctype="application/octet-stream"):
        body = multipart_body([(field, filename, content, ctype)])
        return http_request(
            base_url + "/upload", method="POST", data=body,
            headers={"Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY},
        )
    return _upload


@pytest.fixture
def post(base_url):
    def _post(path, data, headers):
        return http_request(base_url + path, method="POST", data=data, headers=headers)
    return _post


def upload_ok(resp):
    assert resp.status == 200, resp.body
    data = resp.json()
    assert data["ok"] is True
    assert re.fullmatch(r"/datasets/[^/?#]+", data["endpoint"]), data
    return data["endpoint"]


def query_ok(get, endpoint, params=None):
    r = get(endpoint, params)
    assert r.status == 200, r.body
    body = r.json()
    assert body["ok"] is True
    return body


def read_bytes(name):
    return (DATA_DIR / name).read_bytes()


def parse_export(resp):
    assert resp.status == 200, resp.body
    text = resp.body.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text, newline="")))


def as_str_rows(rows):
    return [[str(v) for v in row] for row in rows]


@pytest.fixture
def sortable(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/sortable.csv")
    return endpoint


# ---------------------------------------------------------------- export

def test_export_headers(get, sortable):
    r = get(sortable + "/export")
    assert r.status == 200, r.body
    assert r.headers["Content-Type"].split(";")[0].strip() == "text/csv"
    ds_id = sortable.rsplit("/", 1)[1]
    disp = r.headers["Content-Disposition"]
    assert disp is not None
    assert re.fullmatch(r'\s*attachment\s*;\s*filename="%s\.csv"\s*' % re.escape(ds_id), disp), disp


def test_export_full_content_source_order(get, sortable):
    rows = parse_export(get(sortable + "/export"))
    assert rows[0] == SORTABLE_COLUMNS
    assert rows[1:] == as_str_rows(SORTABLE)


def test_export_applies_filters(get, sortable):
    rows = parse_export(get(sortable + "/export", {"score__exact": "20"}))
    assert rows == [SORTABLE_COLUMNS, ["1", "Carol", "20"], ["3", "Bob", "20"]]


def test_export_applies_sort(get, sortable):
    rows = parse_export(get(sortable + "/export", {"_sort": "name"}))
    assert [r[1] for r in rows[1:]] == ["Alice", "Bob", "Carol", "Dave", "Eve"]
    assert rows[0] == SORTABLE_COLUMNS


def test_export_applies_sort_desc_and_pagination(get, sortable):
    rows = parse_export(get(sortable + "/export",
                            {"_sort_desc": "id", "_size": "2", "_offset": "1"}))
    assert rows == [SORTABLE_COLUMNS, ["4", "Dave", "5"], ["3", "Bob", "20"]]


def test_export_filter_then_sort_then_paginate(get, sortable):
    rows = parse_export(get(sortable + "/export", {
        "score__less": "15", "_sort": "name", "_size": "2", "_offset": "1"}))
    # score < 15 -> Alice(10), Dave(5), Eve(10); sorted by name; skip 1, take 2.
    assert rows == [SORTABLE_COLUMNS, ["4", "Dave", "5"], ["5", "Eve", "10"]]


def test_export_matches_json_query(get, sortable):
    params = {"score__greater": "5", "_sort_desc": "score", "_size": "3"}
    body = query_ok(get, sortable, params)
    rows = parse_export(get(sortable + "/export", params))
    assert rows[0] == body["columns"]
    assert rows[1:] == as_str_rows(body["rows"])


def test_export_default_page_size(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/many.csv")
    rows = parse_export(get(endpoint + "/export"))
    assert rows[0] == ["n", "label"]
    assert len(rows) - 1 == 100
    assert rows[1] == ["1", "row1"] and rows[100] == ["100", "row100"]


def test_export_ignores_shape_rowid_total(get, sortable):
    plain = parse_export(get(sortable + "/export"))
    for params in ({"_shape": "objects"}, {"_rowid": "hide"}, {"_total": "hide"},
                   {"_shape": "objects", "_rowid": "hide", "_total": "hide"}):
        assert parse_export(get(sortable + "/export", params)) == plain, params


def test_export_empty_result_has_header(get, sortable):
    rows = parse_export(get(sortable + "/export", {"name__exact": "Nobody"}))
    assert rows == [SORTABLE_COLUMNS]


def test_export_quotes_special_values(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/quoted.csv")
    rows = parse_export(get(endpoint + "/export"))
    assert rows == [["id", "note"], ["1", "hello, world"], ["2", 'say "hi"'],
                    ["3", "line1\nline2"]]


def test_export_unknown_dataset_404(get):
    assert_error(get("/datasets/doesnotexist0000/export"), 404)


def test_export_invalid_controls_400(get, sortable):
    assert_error(get(sortable + "/export", {"_size": "0"}), 400)
    assert_error(get(sortable + "/export", {"_sort": "nope"}), 400)
    assert_error(get(sortable + "/export", {"nope__exact": "x"}), 400)


def test_export_deterministic(get, sortable):
    a = get(sortable + "/export", {"_sort": "score"})
    b = get(sortable + "/export", {"_sort": "score"})
    assert a.status == b.status == 200
    assert parse_export(a) == parse_export(b)


# ---------------------------------------------------------------- upload

def test_upload_csv_file_field(upload, get):
    endpoint = upload_ok(upload(read_bytes("sortable.csv"), "sortable.csv", ctype="text/csv"))
    body = query_ok(get, endpoint)
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE


def test_upload_attachment_field(upload, get):
    endpoint = upload_ok(upload(read_bytes("comma.csv"), "comma.csv",
                                field="attachment", ctype="text/csv"))
    body = query_ok(get, endpoint)
    assert body["columns"] == ["name", "age", "score", "start"]
    assert body["rows"][0] == ["Alice", 30, 88.5, "08:30"]


def test_upload_same_bytes_same_id(upload):
    data = read_bytes("tab.csv")
    a = upload_ok(upload(data, "tab.csv"))
    b = upload_ok(upload(data, "renamed.csv"))
    c = upload_ok(upload(data, "tab.csv", field="attachment"))
    assert a == b == c


def test_upload_different_bytes_different_id(upload):
    a = upload_ok(upload(read_bytes("tab.csv"), "x.csv"))
    b = upload_ok(upload(read_bytes("semicolon.csv"), "x.csv"))
    assert a != b


def test_uploaded_dataset_supports_query_and_export(upload, get):
    endpoint = upload_ok(upload(read_bytes("sortable.csv"), "sortable.csv"))
    body = query_ok(get, endpoint, {"_sort": "name", "_size": "1"})
    assert body["rows"] == [[2, "Alice", 10]]
    rows = parse_export(get(endpoint + "/export", {"_sort": "name", "_size": "1"}))
    assert rows == [SORTABLE_COLUMNS, ["2", "Alice", "10"]]


def test_upload_non_multipart_415(post):
    r = post("/upload", b'{"file": "x"}', {"Content-Type": "application/json"})
    assert_error(r, 415)


def test_upload_urlencoded_415(post):
    r = post("/upload", b"file=a%2Cb%0A1%2C2", {"Content-Type": "application/x-www-form-urlencoded"})
    assert_error(r, 415)


def test_upload_missing_file_field_400(base_url):
    body = multipart_body([("other", "data.csv", read_bytes("comma.csv"), "text/csv")])
    r = http_request(base_url + "/upload", method="POST", data=body,
                     headers={"Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY})
    assert_error(r, 400)


def test_upload_malformed_multipart_400(post):
    r = post("/upload", b"this is not a multipart body at all",
             {"Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY})
    assert_error(r, 400)


def test_upload_multipart_without_boundary_400(post):
    body = multipart_body([("file", "data.csv", read_bytes("comma.csv"), "text/csv")])
    r = post("/upload", body, {"Content-Type": "multipart/form-data"})
    assert_error(r, 400)


def test_upload_non_tabular_csv_400(upload):
    assert_error(upload(read_bytes("header_only.csv"), "header_only.csv"), 400)


def test_upload_unrecognized_format_400(upload):
    assert_error(upload(read_bytes("garbage.bin"), "garbage.bin"), 400)


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_upload_spreadsheet_first_sheet(upload, get, name):
    endpoint = upload_ok(upload(read_bytes(name), name))
    body = query_ok(get, endpoint)
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["columns"] != SECOND_SHEET_COLUMNS
    assert body["rows"] == SORTABLE
    assert body["total"] == 5


@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_convert_spreadsheet_first_sheet(convert, get, files_base, name):
    endpoint, body = ingest(convert, get, files_base + "/" + name)
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE


@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_spreadsheet_query_and_export(upload, get, name):
    endpoint = upload_ok(upload(read_bytes(name), name))
    body = query_ok(get, endpoint, {"score__exact": "20", "_sort_desc": "id"})
    assert body["rows"] == [[3, "Bob", 20], [1, "Carol", 20]]
    rows = parse_export(get(endpoint + "/export", {"_sort": "name", "_size": "2"}))
    assert rows[0] == SORTABLE_COLUMNS
    assert [r[1] for r in rows[1:]] == ["Alice", "Bob"]


@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_spreadsheet_reupload_same_id(upload, name):
    data = read_bytes(name)
    assert upload_ok(upload(data, name)) == upload_ok(upload(data, name))


def test_spreadsheet_ignores_charset(convert, get, files_base):
    endpoint, body = ingest(convert, get, files_base + "/sheet.xlsx", charset="latin-1")
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE


def test_upload_spreadsheet_header_only_first_sheet_400(upload):
    # First sheet has a header but no data rows; a later sheet has data.
    assert_error(upload(read_bytes("header_only.xlsx"), "header_only.xlsx"), 400)


def test_convert_spreadsheet_header_only_first_sheet_400(convert, files_base):
    assert_error(convert(files_base + "/header_only.xlsx"), 400)


def test_convert_unrecognized_format_400(convert, files_base):
    assert_error(convert(files_base + "/garbage.bin"), 400)
