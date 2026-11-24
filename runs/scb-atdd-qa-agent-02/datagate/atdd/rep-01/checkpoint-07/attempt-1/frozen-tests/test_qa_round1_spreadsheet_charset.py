"""QA round 1: /convert ignores `charset` for .xls/.xlsx sources.

Spec (checkpoint 4): "`charset` applies only to text CSV sources."  For
spreadsheet sources any charset value, even an unknown or malformed one,
must be ignored; an invalid charset on a CSV source is still HTTP 400.
"""
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from _make_spreadsheets import make_xls, make_xlsx

ABC_SHEETS = [
    ("Sheet1", [["a", "b", "c"], ["a1", "b1", "z"], ["a2", "b2", "a"]]),
]
EXPECTED_ROWS = [["a1", "b1", "z"], ["a2", "b2", "a"]]

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLS_TYPE = "application/vnd.ms-excel"

FILES = {
    "/abc.xlsx": (make_xlsx(ABC_SHEETS), XLSX_TYPE),
    "/abc.xls": (make_xls(ABC_SHEETS), XLS_TYPE),
    "/abc.csv": (b"a,b,c\na1,b1,z\na2,b2,a\n", "text/csv"),
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path not in FILES:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body, ctype = FILES[path]
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def sheet_base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()
    server.server_close()


BAD_CHARSETS = ["bad-charset-name", "not a charset!!", "utf-8;;x"]


@pytest.mark.parametrize("charset", BAD_CHARSETS)
@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_invalid_charset_ignored(client, sheet_base, ext, charset):
    status, _, body = client.convert(sheet_base + "/abc." + ext, charset=charset)
    assert status == 200, body
    assert body["ok"] is True, body
    assert set(body) == {"ok", "endpoint"}, body
    status, _, data = client.get(body["endpoint"])
    assert status == 200, data
    assert data["ok"] is True, data
    assert data["columns"] == ["a", "b", "c"]
    assert data["rows"] == EXPECTED_ROWS


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_invalid_charset_same_dataset_as_no_charset(
        client, sheet_base, ext):
    s1, _, b1 = client.convert(sheet_base + "/abc." + ext)
    assert s1 == 200, b1
    s2, _, b2 = client.convert(sheet_base + "/abc." + ext, charset="bad-charset-name")
    assert s2 == 200, b2
    assert b2["endpoint"] == b1["endpoint"]


@pytest.mark.parametrize("filename", ["people.xlsx", "people.xls"])
def test_convert_spreadsheet_invalid_charset_ignored_shared_fixture(
        client, csv_base, filename):
    status, _, body = client.convert(csv_base + "/" + filename,
                                     charset="bad-charset-name")
    assert status == 200, body
    assert body["ok"] is True, body


def test_convert_csv_invalid_charset_still_400(client, sheet_base):
    # Regression guard: charset is still validated for CSV sources.
    status, _, body = client.convert(sheet_base + "/abc.csv",
                                     charset="bad-charset-name")
    assert status == 400, body
    assert body["ok"] is False, body
    assert isinstance(body.get("error"), str) and body["error"], body
