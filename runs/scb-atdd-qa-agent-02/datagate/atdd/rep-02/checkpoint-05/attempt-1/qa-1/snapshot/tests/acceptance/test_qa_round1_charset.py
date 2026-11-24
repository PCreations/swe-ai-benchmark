"""QA round 1 (checkpoint 4): `charset` applies only to text CSV sources.

GET /convert must ignore an unknown/malformed charset when the fetched
source is a spreadsheet (.xlsx/.xls), exactly like POST /upload does,
while still rejecting it (HTTP 400) for CSV sources.
"""

import pytest

from test_datagate import assert_error, convert, load

BAD_CHARSETS = ["bad-charset-name", "%%%not a charset%%%"]


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
@pytest.mark.parametrize("charset", BAD_CHARSETS)
def test_convert_spreadsheet_invalid_charset_ignored(datagate, file_server, get, ext, charset):
    _, p = load(get, datagate, f"{file_server}/letters.{ext}", charset=charset)
    assert p["columns"] == ["col a", "col b", "col c"]
    assert p["rows"] == [["a1", "b1", "z"], ["a2", "b2", "a"]]


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_invalid_charset_same_dataset(datagate, file_server, get, ext):
    src = f"{file_server}/letters.{ext}"
    plain, _ = load(get, datagate, src)
    with_bad, _ = load(get, datagate, src, charset="bad-charset-name")
    assert with_bad == plain


def test_convert_csv_invalid_charset_still_rejected(datagate, file_server, get):
    r = convert(get, datagate, file_server + "/comma.csv", charset="bad-charset-name")
    assert_error(r, 400)
