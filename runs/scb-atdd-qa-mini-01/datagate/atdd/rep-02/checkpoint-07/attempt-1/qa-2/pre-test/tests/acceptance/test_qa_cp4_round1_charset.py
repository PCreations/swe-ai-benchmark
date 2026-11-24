"""QA round 1 (checkpoint 4): `charset` applies only to text CSV sources.

For spreadsheet sources (.xls / .xlsx) the charset parameter must be ignored,
even when it names an unknown encoding.
"""
import pytest

from test_export_upload import (SORTABLE_COLUMNS, SORTABLE_ROWS, nums_equal,
                                ok, register_sheet)


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_invalid_charset_ignored(client, remote, ext):
    path = register_sheet("sortable." + ext)
    resp = client.convert(remote + path, charset="bad-charset-name")
    body = ok(resp)
    assert set(body) == {"ok", "endpoint"}
    data = ok(client.get(body["endpoint"]))
    assert data["columns"] == SORTABLE_COLUMNS
    assert len(data["rows"]) == 5
    for actual, expected in zip(data["rows"], SORTABLE_ROWS):
        nums_equal(actual, expected)


@pytest.mark.parametrize("ext", ["xlsx", "xls"])
def test_convert_spreadsheet_valid_charset_ignored(client, remote, ext):
    path = register_sheet("sortable." + ext)
    plain = ok(client.convert(remote + path))["endpoint"]
    with_cs = ok(client.convert(remote + path, charset="latin-1"))["endpoint"]
    assert plain == with_cs
    data = ok(client.get(with_cs))
    assert data["columns"] == SORTABLE_COLUMNS
    for actual, expected in zip(data["rows"], SORTABLE_ROWS):
        nums_equal(actual, expected)


def test_csv_invalid_charset_still_rejected(client, remote):
    resp = client.convert(remote + "/files/comma.csv",
                          charset="bad-charset-name")
    assert resp.status == 400, (resp.status, resp.body)
    assert resp.json()["ok"] is False
