"""Acceptance tests: CSV export, file upload, and spreadsheet (.xls/.xlsx) ingestion.

Spreadsheet fixtures in data/ are static files:
  sheet.xls / sheet.xlsx   first sheet "Data" = SHEET_COLS + SHEET_ROWS, second sheet "Other"
  header_only.xlsx         first sheet has only a header row (second sheet has data)
  empty_first.xlsx         first sheet empty (second sheet has data)
"""
import csv
import io
import os
import re
import urllib.parse

import pytest

from conftest import DATA_DIR
from test_datagate import assert_error

ENDPOINT_RE = re.compile(r"^/datasets/([^/?#\s]+)$")

SHEET_COLS = ["id", "name", "score", "city"]
SHEET_ROWS = [[1, "Alice", 88.5, "Paris"], [2, "Bob", 92, "Berlin"], [3, "Carol, Jr.", 75.25, "Rome"]]
GARBAGE = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4


def read_data(name):
    with open(os.path.join(DATA_DIR, name), "rb") as f:
        return f.read()


def endpoint_of(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    m = ENDPOINT_RE.match(body["endpoint"])
    assert m, body
    return body["endpoint"]


def convert_ep(server, source, **params):
    return endpoint_of(server.convert(source=source, **params))


def export(server, ep, pairs=()):
    path = ep + "/export"
    if pairs:
        path += "?" + urllib.parse.urlencode(list(pairs))
    return server.request(path)


def csv_rows(resp):
    assert resp.status == 200, (resp.status, resp.body)
    text = resp.body.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text, newline="")))


def multipart(fields, boundary="----datagateTestBoundary7MA4YWxkTrZu0gW"):
    """fields: list of (name, filename-or-None, bytes)."""
    out = b""
    for name, filename, data in fields:
        out += b"--" + boundary.encode() + b"\r\n"
        disp = 'form-data; name="%s"' % name
        if filename is not None:
            disp += '; filename="%s"' % filename
        out += b"Content-Disposition: " + disp.encode() + b"\r\n"
        if filename is not None:
            out += b"Content-Type: application/octet-stream\r\n"
        out += b"\r\n" + data + b"\r\n"
    out += b"--" + boundary.encode() + b"--\r\n"
    return out, "multipart/form-data; boundary=" + boundary


def post(server, path, body, content_type):
    import urllib.request
    import urllib.error
    from conftest import Response
    req = urllib.request.Request(server.base + path, data=body, method="POST",
                                 headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return Response(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, e.headers, e.read())


def upload(server, data, field="file", filename="data.csv"):
    body, ctype = multipart([(field, filename, data)])
    return post(server, "/upload", body, ctype)


def dataset(server, ep):
    r = server.get(ep)
    assert r.status == 200, (r.status, r.body)
    return r.json()


def assert_sheet_dataset(d):
    assert d["ok"] is True
    assert d["columns"] == SHEET_COLS
    assert d["rows"] == SHEET_ROWS


# ================================================================ export

def test_export_headers(server, file_server):
    ep = convert_ep(server, f"{file_server}/sortme.csv")
    ds_id = ENDPOINT_RE.match(ep).group(1)
    r = export(server, ep)
    assert r.status == 200, r.body
    assert r.headers["Content-Type"].split(";")[0].strip().lower() == "text/csv"
    disp = r.headers["Content-Disposition"]
    assert disp.replace(" ", "") == 'attachment;filename="%s.csv"' % ds_id


def test_export_full_content(server, file_server):
    ep = convert_ep(server, f"{file_server}/sortme.csv")
    assert csv_rows(export(server, ep)) == [
        ["id", "name", "grp", "score"],
        ["1", "delta", "b", "30"],
        ["2", "alpha", "a", "10"],
        ["3", "charlie", "b", "20"],
        ["4", "bravo", "a", "10"],
        ["5", "echo", "c", "40"],
    ]


def test_export_quotes_embedded_delimiters(server, file_server):
    ep = convert_ep(server, f"{file_server}/quoted.csv")
    rows = csv_rows(export(server, ep))
    assert rows[0] == ["product", "description", "price"]
    assert [r[:2] for r in rows[1:]] == [["Widget", "Small, blue"], ["Gadget", "Large, red"]]
    assert [float(r[2]) for r in rows[1:]] == [10, 20.5]


def test_export_semicolon_source_written_as_csv(server, file_server):
    ep = convert_ep(server, f"{file_server}/semicolon.csv")
    rows = csv_rows(export(server, ep))
    assert rows[0] == ["city", "population", "area"]
    assert [r[0] for r in rows[1:]] == ["Paris", "Lyon"]
    assert [int(r[1]) for r in rows[1:]] == [2148000, 513000]


def test_export_unicode(server, file_server):
    ep = convert_ep(server, f"{file_server}/utf8.csv")
    assert csv_rows(export(server, ep)) == [
        ["ville", "mot"], ["Montréal", "café"], ["Zürich", "Grüße"], ["Kraków", "żółć"],
    ]


def test_export_applies_filters(server, file_server):
    ep = convert_ep(server, f"{file_server}/filterme.csv")
    rows = csv_rows(export(server, ep, [("city__exact", "Paris")]))
    assert rows[0] == ["id", "name", "city", "unit_price", "code"]
    assert [r[:3] for r in rows[1:]] == [["1", "Alice", "Paris"], ["4", "Bobby", "Paris"]]


def test_export_filter_no_match_header_only(server, file_server):
    ep = convert_ep(server, f"{file_server}/filterme.csv")
    rows = csv_rows(export(server, ep, [("city__exact", "Nowhere")]))
    assert [r for r in rows if r] == [["id", "name", "city", "unit_price", "code"]]


def test_export_applies_sort(server, file_server):
    ep = convert_ep(server, f"{file_server}/sortme.csv")
    rows = csv_rows(export(server, ep, [("_sort", "name")]))
    assert [r[1] for r in rows[1:]] == ["alpha", "bravo", "charlie", "delta", "echo"]


def test_export_filter_sort_paginate_order(server, file_server):
    ep = convert_ep(server, f"{file_server}/sortme.csv")
    pairs = [("score__greater", "10"), ("_sort_desc", "score"), ("_size", "2"), ("_offset", "1")]
    rows = csv_rows(export(server, ep, pairs))
    assert rows == [["id", "name", "grp", "score"], ["1", "delta", "b", "30"], ["3", "charlie", "b", "20"]]


def test_export_matches_dataset_rows(server, file_server):
    ep = convert_ep(server, f"{file_server}/big.csv")
    pairs = [("_size", "5"), ("_offset", "140")]
    d = server.request(ep + "?" + urllib.parse.urlencode(pairs)).json()
    rows = csv_rows(export(server, ep, pairs))
    assert rows[0] == d["columns"]
    assert [[int(r[0]), r[1]] for r in rows[1:]] == d["rows"]


def test_export_default_page_size(server, file_server):
    ep = convert_ep(server, f"{file_server}/big.csv")
    rows = [r for r in csv_rows(export(server, ep)) if r]
    assert len(rows) == 1 + 100
    assert rows[1] == ["1", "row1"] and rows[-1] == ["100", "row100"]


def test_export_ignores_shape_rowid_total(server, file_server):
    ep = convert_ep(server, f"{file_server}/sortme.csv")
    plain = csv_rows(export(server, ep))
    for pairs in ([("_shape", "objects")], [("_rowid", "hide")], [("_total", "hide")],
                  [("_shape", "objects"), ("_rowid", "hide"), ("_total", "hide")],
                  [("_shape", "lists")]):
        assert csv_rows(export(server, ep, pairs)) == plain, pairs


def test_export_unknown_dataset_404(server):
    r = server.request("/datasets/doesnotexist0000/export")
    assert_error(r, 404)


def test_export_invalid_control_400(server, file_server):
    ep = convert_ep(server, f"{file_server}/sortme.csv")
    assert_error(export(server, ep, [("_sort", "nope")]), 400)
    assert_error(export(server, ep, [("_size", "0")]), 400)
    assert_error(export(server, ep, [("name__bogus", "x")]), 400)


def test_dataset_query_unchanged_by_export(server, file_server):
    ep = convert_ep(server, f"{file_server}/sortme.csv")
    export(server, ep)
    d = dataset(server, ep)
    assert d["columns"] == ["id", "name", "grp", "score"]
    assert d["total"] == 5


# ================================================================ upload

def test_upload_csv_file_field(server):
    data = read_data("sortme.csv")
    ep = endpoint_of(upload(server, data))
    d = dataset(server, ep)
    assert d["columns"] == ["id", "name", "grp", "score"]
    assert d["rows"][0] == [1, "delta", "b", 30]
    assert d["total"] == 5


def test_upload_response_shape(server):
    r = upload(server, read_data("basic.csv"))
    assert r.status == 200, r.body
    body = r.json()
    assert set(body) == {"ok", "endpoint"}
    assert body["ok"] is True


def test_upload_attachment_field(server):
    ep = endpoint_of(upload(server, read_data("quoted.csv"), field="attachment"))
    d = dataset(server, ep)
    assert d["columns"] == ["product", "description", "price"]
    assert d["rows"] == [["Widget", "Small, blue", 10], ["Gadget", "Large, red", 20.5]]


def test_upload_same_bytes_same_id(server):
    data = read_data("semicolon.csv")
    a = endpoint_of(upload(server, data, filename="one.csv"))
    b = endpoint_of(upload(server, data, filename="two.csv"))
    c = endpoint_of(upload(server, data, field="attachment", filename="three.csv"))
    assert a == b == c


def test_upload_same_bytes_same_id_across_instances(server, make_server):
    data = read_data("tab.tsv")
    a = endpoint_of(upload(server, data))
    other = make_server()
    b = endpoint_of(upload(other, data))
    assert a == b


def test_upload_different_bytes_different_id(server):
    a = endpoint_of(upload(server, read_data("basic.csv")))
    b = endpoint_of(upload(server, read_data("sortme.csv")))
    assert a != b


def test_upload_with_other_fields(server):
    body, ctype = multipart([("note", None, b"hello"), ("file", "x.csv", read_data("sortme.csv"))])
    ep = endpoint_of(post(server, "/upload", body, ctype))
    assert dataset(server, ep)["total"] == 5


def test_upload_then_export(server):
    ep = endpoint_of(upload(server, read_data("filterme.csv")))
    rows = csv_rows(export(server, ep, [("code__exact", "B2")]))
    assert [r[1] for r in rows[1:]] == ["alice", "Dave"]


def test_upload_non_multipart_415(server):
    r = post(server, "/upload", b'{"file": "a,b\\n1,2\\n"}', "application/json")
    assert_error(r, 415)


def test_upload_urlencoded_415(server):
    r = post(server, "/upload", b"file=a%2Cb%0A1%2C2%0A", "application/x-www-form-urlencoded")
    assert_error(r, 415)


def test_upload_missing_field_400(server):
    body, ctype = multipart([("document", "x.csv", read_data("sortme.csv"))])
    assert_error(post(server, "/upload", body, ctype), 400)


def test_upload_malformed_multipart_400(server):
    ctype = "multipart/form-data; boundary=----neverappears"
    assert_error(post(server, "/upload", b"this is not a multipart body at all", ctype), 400)


def test_upload_multipart_without_boundary_400(server):
    assert_error(post(server, "/upload", b"--x\r\n\r\n", "multipart/form-data"), 400)


def test_upload_non_tabular_csv_400(server):
    assert_error(upload(server, read_data("header_only.csv")), 400)
    assert_error(upload(server, read_data("prose.txt"), filename="prose.txt"), 400)


def test_upload_unrecognized_format_400(server):
    assert_error(upload(server, GARBAGE, filename="image.png"), 400)


# ================================================================ spreadsheets

def test_convert_xlsx(server, file_server):
    assert_sheet_dataset(dataset(server, convert_ep(server, f"{file_server}/sheet.xlsx")))


def test_convert_xls(server, file_server):
    assert_sheet_dataset(dataset(server, convert_ep(server, f"{file_server}/sheet.xls")))


def test_upload_xlsx(server):
    ep = endpoint_of(upload(server, read_data("sheet.xlsx"), filename="sheet.xlsx"))
    assert_sheet_dataset(dataset(server, ep))


def test_upload_xls(server):
    ep = endpoint_of(upload(server, read_data("sheet.xls"), field="attachment", filename="sheet.xls"))
    assert_sheet_dataset(dataset(server, ep))


def test_upload_xlsx_same_bytes_same_id(server):
    data = read_data("sheet.xlsx")
    assert endpoint_of(upload(server, data, filename="a.xlsx")) == \
        endpoint_of(upload(server, data, filename="b.xlsx"))


def test_spreadsheet_only_first_sheet(server, file_server):
    d = dataset(server, convert_ep(server, f"{file_server}/sheet.xlsx"))
    assert "zzz" not in d["columns"]
    assert d["total"] == 3


def test_spreadsheet_query_controls(server, file_server):
    ep = convert_ep(server, f"{file_server}/sheet.xlsx")
    r = server.request(ep + "?" + urllib.parse.urlencode(
        [("_sort_desc", "score"), ("_shape", "objects"), ("_rowid", "hide")]))
    assert r.status == 200, r.body
    assert [row["name"] for row in r.json()["rows"]] == ["Bob", "Alice", "Carol, Jr."]


def test_spreadsheet_filters(server, file_server):
    ep = convert_ep(server, f"{file_server}/sheet.xls")
    r = server.request(ep + "?" + urllib.parse.urlencode([("score__less", "90")]))
    assert r.status == 200, r.body
    assert [row[1] for row in r.json()["rows"]] == ["Alice", "Carol, Jr."]


@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_spreadsheet_export(server, file_server, name):
    ep = convert_ep(server, f"{file_server}/{name}")
    rows = csv_rows(export(server, ep))
    assert rows[0] == SHEET_COLS
    body = [r for r in rows[1:] if r]
    assert [(r[1], r[3]) for r in body] == [("Alice", "Paris"), ("Bob", "Berlin"), ("Carol, Jr.", "Rome")]
    assert [float(r[0]) for r in body] == [1, 2, 3]
    assert [float(r[2]) for r in body] == [88.5, 92, 75.25]


def test_spreadsheet_charset_ignored(server, file_server):
    d = dataset(server, convert_ep(server, f"{file_server}/sheet.xlsx", charset="latin-1"))
    assert_sheet_dataset(d)


@pytest.mark.parametrize("name", ["header_only.xlsx", "empty_first.xlsx"])
def test_convert_non_tabular_first_sheet_400(server, file_server, name):
    assert_error(server.convert(source=f"{file_server}/{name}"), 400)


@pytest.mark.parametrize("name", ["header_only.xlsx", "empty_first.xlsx"])
def test_upload_non_tabular_first_sheet_400(server, name):
    assert_error(upload(server, read_data(name), filename=name), 400)


def test_convert_unrecognized_format_400(server, file_server):
    assert_error(server.convert(source=f"{file_server}/garbage.bin"), 400)
