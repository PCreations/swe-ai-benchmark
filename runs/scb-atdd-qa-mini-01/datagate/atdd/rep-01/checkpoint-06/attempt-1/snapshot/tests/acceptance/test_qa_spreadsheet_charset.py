"""QA round 1: `charset` applies only to text CSV sources, so an invalid
charset name must be ignored (not rejected) for .xls/.xlsx sources."""
import pytest

from test_export_upload import assert_sheet_dataset, convert_ep, dataset


@pytest.mark.parametrize("name", ["sheet.xls", "sheet.xlsx"])
@pytest.mark.parametrize("charset", ["bad-charset-name", "utf-99"])
def test_convert_spreadsheet_invalid_charset_ignored(server, file_server, name, charset):
    d = dataset(server, convert_ep(server, f"{file_server}/{name}", charset=charset))
    assert_sheet_dataset(d)


@pytest.mark.parametrize("name", ["sheet.xls", "sheet.xlsx"])
def test_convert_spreadsheet_invalid_charset_same_dataset(server, file_server, name):
    plain = convert_ep(server, f"{file_server}/{name}")
    bad = convert_ep(server, f"{file_server}/{name}", charset="bad-charset-name")
    assert dataset(server, bad)["rows"] == dataset(server, plain)["rows"]
