"""Acceptance tests: CSV export, file upload, and multi-format ingestion."""

import csv
import io
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import http_get, _files

DATA = Path(__file__).resolve().parent / "data"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

HDR = ["zeta", "alpha", "mid"]
NAMES = ["Alice", "Bob", "Carol"]


class _R:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        import json
        return json.loads(self.body.decode("utf-8"))


def http_post(url, body, content_type, timeout=30):
    headers = {"Content-Length": str(len(body))}
    if content_type is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _opener.open(req, timeout=timeout) as r:
            return _R(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        return _R(e.code, e.headers, e.read())


BOUNDARY = "----datagateTestBoundary7MA4YWxkTrZu0gW"


def multipart(fields):
    """fields: list of (name, filename, content_type, bytes)."""
    out = io.BytesIO()
    for name, filename, ctype, data in fields:
        out.write(f"--{BOUNDARY}\r\n".encode())
        disp = f'Content-Disposition: form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out.write(disp.encode() + b"\r\n")
        if ctype:
            out.write(f"Content-Type: {ctype}\r\n".encode())
        out.write(b"\r\n")
        out.write(data)
        out.write(b"\r\n")
    out.write(f"--{BOUNDARY}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={BOUNDARY}"


XLSX_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLS_CT = "application/vnd.ms-excel"


def upload(server, data, filename="data.csv", field="file", ctype="text/csv"):
    body, ct = multipart([(field, filename, ctype, data)])
    return http_post(server + "/upload", body, ct)


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def assert_error(resp, status=400):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def parse_csv(resp):
    text = resp.body.decode("utf-8-sig")
    return [r for r in csv.reader(io.StringIO(text, newline="")) if r]


@pytest.fixture
def endpoint(server, convert, file_server):
    def _ep(name, charset=None):
        r = convert(f"{file_server}/{name}", charset)
        body = ok(r)
        return server + body["endpoint"]
    return _ep


def export(ep, qs=""):
    return http_get(ep + "/export" + (f"?{qs}" if qs else ""))


def export_ok(ep, qs=""):
    r = export(ep, qs)
    assert r.status == 200, (r.status, r.body)
    return parse_csv(r)


# ======================================================== export

def test_export_headers(endpoint):
    ep = endpoint("sortme.csv")
    dataset_id = ep.rsplit("/", 1)[1]
    r = export(ep)
    assert r.status == 200, r.body
    assert r.headers["Content-Type"].split(";")[0].strip().lower() == "text/csv"
    assert r.headers["Content-Disposition"] == f'attachment; filename="{dataset_id}.csv"'


def test_export_full_content(endpoint):
    rows = export_ok(endpoint("sortme.csv"))
    assert rows == [
        ["id", "name", "grp", "score"],
        ["1", "delta", "b", "3.5"],
        ["2", "alpha", "a", "1.0"],
        ["3", "charlie", "b", "2.25"],
        ["4", "bravo", "a", "4.0"],
        ["5", "echo", "b", "0.5"],
    ]


def test_export_preserves_source_column_order(endpoint):
    rows = export_ok(endpoint("filterme.csv"))
    assert rows[0] == ["id", "name", "city", "price", "qty", "Name"]
    assert len(rows) == 8


def test_export_quoting_roundtrip(endpoint):
    rows = export_ok(endpoint("quoted.csv"))
    assert rows == [
        ["person", "city"],
        ["Smith, John", "Boston"],
        ["Doe, Jane", "New York, NY"],
    ]


def test_export_unicode(endpoint):
    rows = export_ok(endpoint("utf8.csv"))
    assert rows[1][:2] == ["Zoë", "Besançon"]
    assert rows[4][:2] == ["Müller", "Köln"]


def test_export_semicolon_source_written_as_csv(endpoint):
    rows = export_ok(endpoint("semicolon.csv"))
    assert rows[0] == ["city", "population", "area"]
    assert [r[0] for r in rows[1:]] == ["Paris", "Lyon"]


def test_export_empty_cell(endpoint):
    rows = export_ok(endpoint("filterme.csv"), "id__exact=3")
    assert rows == [["id", "name", "city", "price", "qty", "Name"],
                    ["3", "banana", "Paris", "0.25", "", "C"]]


def test_export_applies_filters(endpoint):
    rows = export_ok(endpoint("filterme.csv"), "city__exact=Paris")
    assert [r[1] for r in rows[1:]] == ["apple", "banana"]


def test_export_applies_sort(endpoint):
    rows = export_ok(endpoint("sortme.csv"), "_sort=name")
    assert [r[1] for r in rows[1:]] == ["alpha", "bravo", "charlie", "delta", "echo"]


def test_export_applies_sort_desc(endpoint):
    rows = export_ok(endpoint("sortme.csv"), "_sort_desc=score")
    assert [r[0] for r in rows[1:]] == ["4", "1", "3", "2", "5"]


def test_export_applies_pagination(endpoint):
    rows = export_ok(endpoint("big.csv"), "_size=3&_offset=10")
    assert rows == [["n", "square", "tag"],
                    ["11", "121", "row11"],
                    ["12", "144", "row12"],
                    ["13", "169", "row13"]]


def test_export_default_page_size(endpoint):
    rows = export_ok(endpoint("big.csv"))
    assert len(rows) == 101
    assert rows[-1] == ["100", "10000", "row100"]


def test_export_filter_then_sort_then_paginate(endpoint):
    rows = export_ok(endpoint("sortme.csv"), "grp__exact=b&_sort_desc=score&_size=2&_offset=1")
    assert [r[0] for r in rows[1:]] == ["3", "5"]


def test_export_matches_dataset_rows(endpoint):
    ep = endpoint("filterme.csv")
    qs = "qty__greater=5&_sort=name&_size=3"
    j = http_get(ep + "?" + qs).json()
    rows = export_ok(ep, qs)
    assert rows[0] == j["columns"]
    assert [r[0] for r in rows[1:]] == [str(r[0]) for r in j["rows"]]


@pytest.mark.parametrize("qs", ["_shape=objects", "_rowid=hide", "_total=hide",
                                "_shape=objects&_rowid=hide&_total=hide"])
def test_export_ignores_shape_rowid_total(endpoint, qs):
    ep = endpoint("sortme.csv")
    assert export_ok(ep, qs) == export_ok(ep)


def test_export_no_matching_rows_has_header(endpoint):
    rows = export_ok(endpoint("sortme.csv"), "name__exact=zzz")
    assert rows == [["id", "name", "grp", "score"]]


def test_export_unknown_dataset(server):
    assert_error(http_get(server + "/datasets/doesnotexist0000/export"), 404)


@pytest.mark.parametrize("qs", ["_size=0", "_offset=-1", "_sort=nope",
                                "_shape=table", "nope__exact=1", "id__bogus=1"])
def test_export_invalid_params(endpoint, qs):
    assert_error(export(endpoint("sortme.csv"), qs), 400)


def test_dataset_endpoint_still_json(endpoint):
    r = http_get(endpoint("sortme.csv"))
    assert r.status == 200
    assert r.json()["total"] == 5


# ======================================================== upload

def test_upload_csv(server):
    data = _files()["sortme.csv"]
    body = ok(upload(server, data))
    assert set(body) == {"ok", "endpoint"}
    assert body["endpoint"].startswith("/datasets/")
    d = ok(http_get(server + body["endpoint"]))
    assert d["columns"] == ["id", "name", "grp", "score"]
    assert d["rows"][0] == [1, "delta", "b", 3.5]
    assert d["total"] == 5


def test_upload_attachment_field(server):
    body = ok(upload(server, _files()["small.csv"], field="attachment"))
    d = ok(http_get(server + body["endpoint"]))
    assert d["columns"] == ["a", "b"]
    assert d["rows"] == [[1, 2]]


def test_upload_same_bytes_same_id(server):
    data = _files()["comma.csv"]
    a = ok(upload(server, data))["endpoint"]
    b = ok(upload(server, data))["endpoint"]
    assert a == b


def test_upload_same_bytes_different_field_and_name_same_id(server):
    data = _files()["small2.csv"]
    a = ok(upload(server, data, filename="one.csv", field="file"))["endpoint"]
    b = ok(upload(server, data, filename="two.csv", field="attachment"))["endpoint"]
    assert a == b


def test_upload_different_bytes_different_id(server):
    a = ok(upload(server, _files()["small.csv"]))["endpoint"]
    b = ok(upload(server, _files()["small2.csv"]))["endpoint"]
    assert a != b


def test_upload_then_export(server):
    body = ok(upload(server, _files()["quoted.csv"]))
    r = http_get(server + body["endpoint"] + "/export")
    assert r.status == 200
    assert parse_csv(r) == [["person", "city"], ["Smith, John", "Boston"],
                            ["Doe, Jane", "New York, NY"]]


def test_upload_supports_query_controls(server):
    body = ok(upload(server, _files()["sortme.csv"]))
    d = ok(http_get(server + body["endpoint"] + "?grp__exact=a&_sort=name"))
    assert [r[1] for r in d["rows"]] == ["alpha", "bravo"]


def test_upload_xlsx(server):
    body = ok(upload(server, (DATA / "people.xlsx").read_bytes(),
                     filename="people.xlsx", ctype=XLSX_CT))
    d = ok(http_get(server + body["endpoint"]))
    assert d["columns"] == HDR
    assert [r[0] for r in d["rows"]] == NAMES
    assert [r[1] for r in d["rows"]] == [30, 25, 41]
    assert [r[2] for r in d["rows"]] == ["Paris", "Lyon", "Nice"]


def test_upload_xls(server):
    body = ok(upload(server, (DATA / "people.xls").read_bytes(),
                     filename="people.xls", ctype=XLS_CT))
    d = ok(http_get(server + body["endpoint"]))
    assert d["columns"] == HDR
    assert [r[0] for r in d["rows"]] == NAMES
    assert [r[1] for r in d["rows"]] == [30, 25, 41]


def test_upload_xlsx_same_bytes_same_id(server):
    data = (DATA / "people.xlsx").read_bytes()
    a = ok(upload(server, data, filename="people.xlsx", ctype=XLSX_CT))["endpoint"]
    b = ok(upload(server, data, filename="people.xlsx", ctype=XLSX_CT))["endpoint"]
    c = ok(upload(server, (DATA / "people_alt.xlsx").read_bytes(),
                  filename="people_alt.xlsx", ctype=XLSX_CT))["endpoint"]
    assert a == b
    assert a != c


def test_upload_non_multipart_json(server):
    assert_error(http_post(server + "/upload", b'{"file": "a,b"}', "application/json"), 415)


def test_upload_non_multipart_raw_csv(server):
    assert_error(http_post(server + "/upload", _files()["small.csv"], "text/csv"), 415)


def test_upload_non_multipart_form_urlencoded(server):
    assert_error(http_post(server + "/upload", b"file=a%2Cb",
                           "application/x-www-form-urlencoded"), 415)


def test_upload_no_content_type(server):
    assert_error(http_post(server + "/upload", b"a,b\n1,2\n", None), 415)


def test_upload_missing_file_field(server):
    body, ct = multipart([("other", "data.csv", "text/csv", _files()["small.csv"])])
    assert_error(http_post(server + "/upload", body, ct), 400)


def test_upload_empty_multipart(server):
    body = f"--{BOUNDARY}--\r\n".encode()
    assert_error(http_post(server + "/upload", body,
                           f"multipart/form-data; boundary={BOUNDARY}"), 400)


def test_upload_multipart_missing_boundary(server):
    body, _ = multipart([("file", "data.csv", "text/csv", _files()["small.csv"])])
    assert_error(http_post(server + "/upload", body, "multipart/form-data"), 400)


def test_upload_malformed_multipart_body(server):
    assert_error(http_post(server + "/upload", b"this is not multipart at all",
                           f"multipart/form-data; boundary={BOUNDARY}"), 400)


def test_upload_unsupported_format(server):
    assert_error(upload(server, _files()["image.png"], filename="image.png",
                        ctype="image/png"), 400)


def test_upload_not_tabular_csv(server):
    assert_error(upload(server, _files()["header_only.csv"]), 400)


def test_upload_empty_file(server):
    assert_error(upload(server, b""), 400)


def test_upload_xlsx_header_only_first_sheet(server):
    assert_error(upload(server, (DATA / "header_only.xlsx").read_bytes(),
                        filename="header_only.xlsx", ctype=XLSX_CT), 400)


def test_upload_get_not_allowed(server):
    r = http_get(server + "/upload")
    assert r.status in (404, 405), r.body
    assert r.json()["ok"] is False


# ======================================================== multi-format /convert

@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet(endpoint, name):
    d = ok(http_get(endpoint(name)))
    assert d["columns"] == HDR
    assert d["total"] == 3
    assert [r[0] for r in d["rows"]] == NAMES
    assert [r[1] for r in d["rows"]] == [30, 25, 41]
    assert [r[2] for r in d["rows"]] == ["Paris", "Lyon", "Nice"]


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_first_sheet_only(endpoint, name):
    d = ok(http_get(endpoint(name)))
    assert "other_col" not in d["columns"]
    assert all(r[0] != "nope" for r in d["rows"])


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_objects_shape_order(endpoint, name):
    d = ok(http_get(endpoint(name) + "?_shape=objects&_rowid=hide"))
    assert list(d["rows"][0].keys()) == HDR
    assert d["rows"][0]["zeta"] == "Alice"


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_filter_sort(endpoint, name):
    d = ok(http_get(endpoint(name) + "?alpha__greater=26&_sort_desc=alpha"))
    assert [r[0] for r in d["rows"]] == ["Carol", "Alice"]


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_export(endpoint, name):
    rows = export_ok(endpoint(name), "_sort=zeta")
    assert rows[0] == HDR
    assert [r[0] for r in rows[1:]] == NAMES
    assert [r[2] for r in rows[1:]] == ["Paris", "Lyon", "Nice"]
    assert [float(r[1]) for r in rows[1:]] == [30, 25, 41]


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_charset_ignored(endpoint, name):
    d = ok(http_get(endpoint(name, charset="latin-1")))
    assert d["columns"] == HDR
    assert [r[0] for r in d["rows"]] == NAMES


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls"])
def test_convert_spreadsheet_header_only_first_sheet(convert, file_server, name):
    assert_error(convert(f"{file_server}/{name}"), 400)


@pytest.mark.parametrize("name", ["image.png", "fake.xlsx"])
def test_convert_unrecognized_format(convert, file_server, name):
    assert_error(convert(f"{file_server}/{name}"), 400)


def test_convert_csv_charset_still_applies(load, file_server):
    d = load(f"{file_server}/latin1.csv", charset="latin-1")
    assert d["rows"][0] == ["Zoé", "Besançon"]
