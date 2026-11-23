"""QA round 1: `charset` applies only to text CSV sources.

For spreadsheet sources (.xls / .xlsx) any charset value, even one that is not
a known encoding, must be ignored and the first worksheet ingested normally.
"""

import pytest

from test_export_upload import SHEET_COLUMNS, SHEET_ROWS


@pytest.mark.parametrize("name", ["people.xls", "people.xlsx"])
def test_convert_spreadsheet_invalid_charset_ignored(dg, fixture_server, name):
    status, _, body = dg.convert(fixture_server + "/" + name, charset="bad-charset-name")
    assert status == 200, body
    assert body["ok"] is True
    status, _, data = dg.get(body["endpoint"])
    assert status == 200, data
    assert data["columns"] == SHEET_COLUMNS
    assert data["rows"] == SHEET_ROWS


@pytest.mark.parametrize("name", ["people.xls", "people.xlsx"])
def test_convert_spreadsheet_invalid_charset_same_dataset(dg, fixture_server, name):
    _, _, plain = dg.convert(fixture_server + "/" + name)
    status, _, body = dg.convert(fixture_server + "/" + name, charset="bad-charset-name")
    assert status == 200, body
    assert body["endpoint"] == plain["endpoint"]


def test_convert_csv_invalid_charset_still_rejected(dg, fixture_server):
    status, _, body = dg.convert(fixture_server + "/comma.csv", charset="bad-charset-name")
    assert status == 400
    assert body["ok"] is False
