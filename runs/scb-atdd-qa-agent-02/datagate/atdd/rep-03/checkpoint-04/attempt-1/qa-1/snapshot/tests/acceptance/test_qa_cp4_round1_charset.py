"""QA round 1 (checkpoint 4): `charset` applies only to text CSV sources.

For .xls/.xlsx content an invalid charset must be ignored (on /convert and on
/upload); for CSV content it must still be rejected with HTTP 400.
"""
import pytest

from conftest import FILES
from test_cp4_export_upload import fetch, upload_raw
from test_datagate import assert_error, convert_ok

ROWS = [["a1", "b1", "z"], ["a2", "b2", "a"]]
BAD = "bad-charset-name"


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_invalid_charset_ignored(dg, files_base, ext):
    ep = convert_ok(dg, f"{files_base}/qa_charset.{ext}", charset=BAD)
    data = fetch(dg, ep)
    assert data["columns"] == ["c1", "c2", "c3"]
    assert data["rows"] == ROWS


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_invalid_charset_same_id_as_without(dg, files_base, ext):
    src = f"{files_base}/qa_charset.{ext}"
    assert convert_ok(dg, src, charset=BAD) == convert_ok(dg, src)


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_upload_spreadsheet_invalid_charset_field_ignored(dg, ext):
    status, data = upload_raw(dg, [("charset", None, BAD.encode()),
                                   ("file", f"book.{ext}", FILES[f"/qa_charset.{ext}"])])
    assert status == 200, (status, data)
    assert data["ok"] is True
    rows = fetch(dg, data["endpoint"])["rows"]
    assert rows == ROWS


def test_convert_csv_invalid_charset_still_400(dg, files_base):
    status, _, data = dg.convert({"source": files_base + "/qa_charset.csv", "charset": BAD})
    assert_error(status, data, 400)
