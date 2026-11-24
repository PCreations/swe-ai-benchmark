"""Acceptance tests for checkpoint 4: CSV export, file upload, spreadsheets."""
import csv
import io
import os
import urllib.error
import urllib.request

import pytest

from conftest import Response, register

HERE = os.path.dirname(__file__)
SHEETS_DIR = os.path.join(HERE, "sheets")
DATA_DIR = os.path.join(HERE, "data")

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLS_TYPE = "application/vnd.ms-excel"
SHEET_TYPES = {"xlsx": XLSX_TYPE, "xls": XLS_TYPE}

SORTABLE_COLUMNS = ["id", "name", "score", "city"]
SORTABLE_ROWS = [
    [1, "delta", 30, "Paris"],
    [2, "alpha", 10, "Lyon"],
    [3, "charlie", 20, "Paris"],
    [4, "bravo", 10, "Nice"],
    [5, "echo", 20, "Lyon"],
]


# ----------------------------------------------------------------- helpers

def read_bytes(directory, name):
    with open(os.path.join(directory, name), "rb") as fh:
        return fh.read()


def src(remote, name):
    return "%s/files/%s" % (remote, name)


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def endpoint(client, remote, name):
    return ok(client.convert(src(remote, name)))["endpoint"]


def export(client, ep, params=None):
    return client.get(ep + "/export", params)


def parse_csv(resp):
    assert resp.status == 200, (resp.status, resp.body)
    text = resp.body.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text, newline="")))


def post(client, path, body, content_type, timeout=20):
    headers = {}
    if content_type is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(client.base + path, data=body,
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return Response(resp.status, resp.headers, resp.read())
    except urllib.error.HTTPError as err:
        return Response(err.code, err.headers, err.read())


BOUNDARY = "----datagateTestBoundary7MA4YWxkTrZu0gW"


def multipart(fields):
    """fields: list of (name, filename or None, content-type or None, bytes)."""
    out = io.BytesIO()
    for name, filename, ctype, data in fields:
        out.write(("--%s\r\n" % BOUNDARY).encode())
        disp = 'Content-Disposition: form-data; name="%s"' % name
        if filename is not None:
            disp += '; filename="%s"' % filename
        out.write((disp + "\r\n").encode())
        if ctype is not None:
            out.write(("Content-Type: %s\r\n" % ctype).encode())
        out.write(b"\r\n")
        out.write(data)
        out.write(b"\r\n")
    out.write(("--%s--\r\n" % BOUNDARY).encode())
    return out.getvalue(), "multipart/form-data; boundary=%s" % BOUNDARY


def upload(client, data, filename="data.csv", field="file", ctype="text/csv"):
    body, content_type = multipart([(field, filename, ctype, data)])
    return post(client, "/upload", body, content_type)


def upload_ok(client, data, **kw):
    body = ok(upload(client, data, **kw))
    assert set(body) == {"ok", "endpoint"}
    assert body["endpoint"].startswith("/datasets/")
    return body["endpoint"]


def register_sheet(name):
    ext = name.rsplit(".", 1)[1]
    path = "/sheets/" + name
    register(path, read_bytes(SHEETS_DIR, name), SHEET_TYPES[ext])
    return path


def nums_equal(actual, expected):
    """Spreadsheet numbers may come back as int or float; compare by value."""
    assert len(actual) == len(expected)
    for a, e in zip(actual, expected):
        assert a == e, (actual, expected)


# ----------------------------------------------------------------- export

def test_export_headers(client, remote):
    ep = endpoint(client, remote, "sortable.csv")
    r = export(client, ep)
    assert r.status == 200, (r.status, r.body)
    assert r.headers["Content-Type"].split(";")[0].strip() == "text/csv"
    dataset_id = ep.rsplit("/", 1)[1]
    assert r.headers["Content-Disposition"] == (
        'attachment; filename="%s.csv"' % dataset_id)


def test_export_full_content(client, remote):
    rows = parse_csv(export(client, endpoint(client, remote, "sortable.csv")))
    assert rows == [
        ["id", "name", "score", "city"],
        ["1", "delta", "30", "Paris"],
        ["2", "alpha", "10", "Lyon"],
        ["3", "charlie", "20", "Paris"],
        ["4", "bravo", "10", "Nice"],
        ["5", "echo", "20", "Lyon"],
    ]


def test_export_quoting_roundtrips(client, remote):
    rows = parse_csv(export(client, endpoint(client, remote, "quoted.csv")))
    assert rows == [["name", "note"], ["Smith, John", 'said "hi"'],
                    ["Doe", "plain"]]


def test_export_semicolon_source_is_comma_csv(client, remote):
    ep = endpoint(client, remote, "semicolon.csv")
    data = ok(client.get(ep))
    rows = parse_csv(export(client, ep))
    assert rows[0] == data["columns"]
    assert len(rows) == 1 + len(data["rows"])


def test_export_empty_cell_is_empty_field(client, remote):
    ep = endpoint(client, remote, "filterable.csv")
    rows = parse_csv(export(client, ep, [("id__exact", "5")]))
    assert rows == [["id", "name", "score", "city", "code"],
                    ["5", "echo", "", "Lyon", "A2"]]


def test_export_applies_filters(client, remote):
    ep = endpoint(client, remote, "sortable.csv")
    rows = parse_csv(export(client, ep, [("city__exact", "Paris")]))
    assert rows == [["id", "name", "score", "city"],
                    ["1", "delta", "30", "Paris"],
                    ["3", "charlie", "20", "Paris"]]


def test_export_applies_sort(client, remote):
    ep = endpoint(client, remote, "sortable.csv")
    rows = parse_csv(export(client, ep, [("_sort", "name")]))
    assert [r[1] for r in rows[1:]] == ["alpha", "bravo", "charlie", "delta", "echo"]
    rows = parse_csv(export(client, ep, [("_sort_desc", "id")]))
    assert [r[0] for r in rows[1:]] == ["5", "4", "3", "2", "1"]


def test_export_filter_sort_paginate_order(client, remote):
    ep = endpoint(client, remote, "sortable.csv")
    params = [("score__greater", "10"), ("_sort_desc", "name"),
              ("_size", "2"), ("_offset", "1")]
    rows = parse_csv(export(client, ep, params))
    # filtered: delta, charlie, echo -> sorted desc: echo, delta, charlie
    assert rows == [["id", "name", "score", "city"],
                    ["1", "delta", "30", "Paris"],
                    ["3", "charlie", "20", "Paris"]]


def test_export_matches_json_view(client, remote):
    ep = endpoint(client, remote, "sortable.csv")
    params = [("city__contains", "i"), ("_sort", "score")]
    data = ok(client.get(ep, params))
    rows = parse_csv(export(client, ep, params))
    assert rows[0] == data["columns"]
    assert [r[0] for r in rows[1:]] == [str(r[0]) for r in data["rows"]]


def test_export_default_page_size(client, remote):
    rows = parse_csv(export(client, endpoint(client, remote, "many.csv")))
    assert len(rows) == 101
    assert rows[1][0] == "1" and rows[100][0] == "100"


def test_export_size_and_offset(client, remote):
    ep = endpoint(client, remote, "many.csv")
    rows = parse_csv(export(client, ep, [("_size", "3"), ("_offset", "140")]))
    assert [r[0] for r in rows[1:]] == ["141", "142", "143"]
    rows = parse_csv(export(client, ep, [("_size", "1000")]))
    assert len(rows) == 151


def test_export_offset_past_end_has_only_header(client, remote):
    ep = endpoint(client, remote, "sortable.csv")
    rows = parse_csv(export(client, ep, [("_offset", "50")]))
    assert rows == [["id", "name", "score", "city"]]


def test_export_no_matches_has_only_header(client, remote):
    ep = endpoint(client, remote, "sortable.csv")
    rows = parse_csv(export(client, ep, [("city__exact", "Berlin")]))
    assert rows == [["id", "name", "score", "city"]]


@pytest.mark.parametrize("params", [
    [("_shape", "objects")],
    [("_rowid", "hide")],
    [("_total", "hide")],
    [("_shape", "objects"), ("_rowid", "hide"), ("_total", "hide")],
])
def test_export_ignores_shape_rowid_total(client, remote, params):
    ep = endpoint(client, remote, "sortable.csv")
    plain = parse_csv(export(client, ep))
    assert parse_csv(export(client, ep, params)) == plain
    assert plain[0] == ["id", "name", "score", "city"]


def test_export_unknown_dataset_404(client):
    assert_error(client.get("/datasets/doesnotexist0000/export"), 404)


@pytest.mark.parametrize("params", [
    [("_size", "0")],
    [("_offset", "-1")],
    [("_shape", "table")],
    [("_sort", "nope")],
    [("nope__exact", "1")],
    [("score__between", "1")],
    [("score__less", "abc")],
])
def test_export_invalid_params_400(client, remote, params):
    ep = endpoint(client, remote, "sortable.csv")
    assert_error(export(client, ep, params), 400)


# ----------------------------------------------------------------- upload

def test_upload_csv_file_field(client):
    data = read_bytes(DATA_DIR, "sortable.csv")
    ep = upload_ok(client, data, filename="sortable.csv")
    body = ok(client.get(ep))
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE_ROWS


def test_upload_csv_attachment_field(client):
    data = b"a,b\n1,x\n2,y\n"
    ep = upload_ok(client, data, field="attachment", filename="ab.csv")
    body = ok(client.get(ep))
    assert body["columns"] == ["a", "b"]
    assert body["rows"] == [[1, "x"], [2, "y"]]


def test_upload_same_bytes_same_id(client):
    data = b"k,v\n1,one\n2,two\n"
    first = upload_ok(client, data, filename="kv.csv")
    second = upload_ok(client, data, filename="kv.csv")
    assert first == second
    assert ok(client.get(second))["rows"] == [[1, "one"], [2, "two"]]


def test_upload_different_bytes_different_id(client):
    first = upload_ok(client, b"k,v\n1,one\n", filename="kv.csv")
    second = upload_ok(client, b"k,v\n1,uno\n", filename="kv.csv")
    assert first != second
    assert ok(client.get(first))["rows"] == [[1, "one"]]
    assert ok(client.get(second))["rows"] == [[1, "uno"]]


def test_uploaded_dataset_supports_queries_and_export(client):
    data = read_bytes(DATA_DIR, "sortable.csv")
    ep = upload_ok(client, data, filename="sortable.csv")
    body = ok(client.get(ep, [("city__exact", "Lyon"), ("_sort_desc", "id")]))
    assert body["rows"] == [[5, "echo", 20, "Lyon"], [2, "alpha", 10, "Lyon"]]
    rows = parse_csv(export(client, ep, [("_sort", "name"), ("_size", "2")]))
    assert rows == [["id", "name", "score", "city"],
                    ["2", "alpha", "10", "Lyon"],
                    ["4", "bravo", "10", "Nice"]]


def test_upload_with_extra_fields(client):
    body, ctype = multipart([
        ("comment", None, None, b"hello"),
        ("file", "x.csv", "text/csv", b"p,q\n1,2\n"),
    ])
    ep = ok(post(client, "/upload", body, ctype))["endpoint"]
    assert ok(client.get(ep))["rows"] == [[1, 2]]


@pytest.mark.parametrize("content_type,body", [
    ("application/json", b'{"file": "a,b\\n1,2\\n"}'),
    ("application/x-www-form-urlencoded", b"file=a%2Cb%0A1%2C2%0A"),
    ("text/csv", b"a,b\n1,2\n"),
    (None, b"a,b\n1,2\n"),
])
def test_upload_non_multipart_415(client, content_type, body):
    assert_error(post(client, "/upload", body, content_type), 415)


def test_upload_missing_file_field_400(client):
    body, ctype = multipart([("other", "x.csv", "text/csv", b"a,b\n1,2\n")])
    assert_error(post(client, "/upload", body, ctype), 400)


def test_upload_malformed_multipart_400(client):
    ctype = "multipart/form-data; boundary=%s" % BOUNDARY
    body = b"this is not a multipart body at all"
    assert_error(post(client, "/upload", body, ctype), 400)


def test_upload_not_tabular_400(client):
    assert_error(upload(client, b"id,name\n", filename="h.csv"), 400)
    assert_error(upload(client, b"", filename="e.csv"), 400)


def test_upload_unrecognized_binary_format_400(client):
    junk = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01" + bytes(range(256))
    assert_error(upload(client, junk, filename="img.png", ctype="image/png"), 400)


def test_upload_get_not_allowed(client):
    r = client.get("/upload")
    assert r.status in (404, 405), (r.status, r.body)
    assert r.json()["ok"] is False


# ----------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_first_sheet(client, remote, ext):
    path = register_sheet("sortable." + ext)
    body = ok(client.get(ok(client.convert(remote + path))["endpoint"]))
    assert body["columns"] == SORTABLE_COLUMNS
    assert len(body["rows"]) == 5
    for actual, expected in zip(body["rows"], SORTABLE_ROWS):
        nums_equal(actual, expected)
    flat = [v for row in body["rows"] for v in row]
    assert "should" not in flat and "other" not in body["columns"]


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_upload_spreadsheet_first_sheet(client, ext):
    name = "sortable." + ext
    ep = upload_ok(client, read_bytes(SHEETS_DIR, name), filename=name,
                   ctype=SHEET_TYPES[ext])
    body = ok(client.get(ep))
    assert body["columns"] == SORTABLE_COLUMNS
    for actual, expected in zip(body["rows"], SORTABLE_ROWS):
        nums_equal(actual, expected)
    assert len(body["rows"]) == 5


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_upload_spreadsheet_same_bytes_same_id(client, ext):
    name = "sortable." + ext
    data = read_bytes(SHEETS_DIR, name)
    first = upload_ok(client, data, filename=name, ctype=SHEET_TYPES[ext])
    second = upload_ok(client, data, filename=name, ctype=SHEET_TYPES[ext])
    assert first == second


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_spreadsheet_queries_and_export(client, remote, ext):
    path = register_sheet("sortable." + ext)
    ep = ok(client.convert(remote + path))["endpoint"]
    body = ok(client.get(ep, [("score__greater", "15"), ("_sort", "name")]))
    assert [r[1] for r in body["rows"]] == ["charlie", "delta", "echo"]
    rows = parse_csv(export(client, ep, [("city__exact", "Paris")]))
    assert rows[0] == SORTABLE_COLUMNS
    assert [(r[1], r[3]) for r in rows[1:]] == [("delta", "Paris"),
                                                ("charlie", "Paris")]
    assert [float(r[2]) for r in rows[1:]] == [30.0, 20.0]


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls",
                                  "blank_first.xlsx", "blank_first.xls"])
def test_convert_spreadsheet_not_tabular_400(client, remote, name):
    path = register_sheet(name)
    assert_error(client.convert(remote + path), 400)


@pytest.mark.parametrize("name", ["header_only.xlsx", "header_only.xls",
                                  "blank_first.xlsx", "blank_first.xls"])
def test_upload_spreadsheet_not_tabular_400(client, name):
    ext = name.rsplit(".", 1)[1]
    r = upload(client, read_bytes(SHEETS_DIR, name), filename=name,
               ctype=SHEET_TYPES[ext])
    assert_error(r, 400)


def test_convert_unrecognized_binary_format_400(client, remote):
    junk = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01" + bytes(range(256))
    path = register("/sheets/img.png", junk, "image/png")
    assert_error(client.convert(remote + path), 400)


def test_convert_corrupt_xlsx_400(client, remote):
    # ZIP magic but not a valid workbook
    path = register("/sheets/corrupt.xlsx", b"PK\x03\x04" + b"\x00" * 64, XLSX_TYPE)
    assert_error(client.convert(remote + path), 400)


def test_convert_spreadsheet_with_charset_still_works(client, remote):
    # charset applies only to text CSV sources; spreadsheets ignore it
    path = register_sheet("sortable.xlsx")
    r = client.convert(remote + path, charset="latin-1")
    body = ok(client.get(ok(r)["endpoint"]))
    assert body["columns"] == SORTABLE_COLUMNS
    assert len(body["rows"]) == 5


def test_convert_csv_still_works(client, remote):
    body = ok(client.get(endpoint(client, remote, "sortable.csv")))
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE_ROWS
