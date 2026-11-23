"""QA round 1: ``charset`` applies only to text CSV sources.

For .xls/.xlsx sources the ``charset`` parameter must be ignored entirely,
even when it names an unknown encoding.
"""

import urllib.parse

import pytest

import spreadsheets
from conftest import convert
from test_export_upload import assert_book, fetch_json, http_post, multipart

BAD_CHARSETS = ["bad-charset-name", "no-such-encoding-xyz"]


@pytest.mark.parametrize("charset", BAD_CHARSETS)
@pytest.mark.parametrize("name", ["book.xls", "book.xlsx"])
def test_convert_spreadsheet_invalid_charset_ignored(datagate, source_base, name, charset):
    resp = convert(datagate.base, f"{source_base}/{name}", charset=charset)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    assert_book(fetch_json(datagate, body["endpoint"]))


@pytest.mark.parametrize("charset", BAD_CHARSETS)
@pytest.mark.parametrize("data,filename", [
    (spreadsheets.XLS_BOOK, "book.xls"),
    (spreadsheets.XLSX_BOOK, "book.xlsx"),
])
def test_upload_spreadsheet_invalid_charset_ignored(datagate, data, filename, charset):
    body, ctype = multipart([("file", filename, data)])
    qs = urllib.parse.urlencode({"charset": charset})
    resp = http_post(f"{datagate.base}/upload?{qs}", body, ctype)
    assert resp.status == 200, resp.raw
    payload = resp.json()
    assert payload["ok"] is True
    assert_book(fetch_json(datagate, payload["endpoint"]))


def test_convert_csv_invalid_charset_still_rejected(datagate, source_base):
    # Guard: CSV sources still validate charset.
    resp = convert(datagate.base, f"{source_base}/comma.csv", charset="bad-charset-name")
    assert resp.status == 400, resp.raw
    assert resp.json()["ok"] is False
