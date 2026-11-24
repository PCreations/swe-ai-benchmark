"""QA round 1 (checkpoint: export/upload/multi-format).

`charset` applies only to text CSV sources. For .xls/.xlsx sources it must be
ignored entirely -- even an invalid/unknown charset name must not cause an
error.
"""
import pytest

from test_datagate import ingest
from test_export_upload import (
    BOUNDARY, SORTABLE, SORTABLE_COLUMNS, http_request, multipart_body,
    query_ok, read_bytes, upload_ok,
)

BAD_CHARSET = "bad-charset-name"


@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_convert_spreadsheet_invalid_charset_ignored(convert, get, files_base, name):
    endpoint, body = ingest(convert, get, files_base + "/" + name, charset=BAD_CHARSET)
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE


@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_upload_spreadsheet_invalid_charset_ignored(base_url, get, name):
    body = multipart_body([("file", name, read_bytes(name), "application/octet-stream")])
    resp = http_request(
        base_url + "/upload?charset=" + BAD_CHARSET, method="POST", data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY},
    )
    endpoint = upload_ok(resp)
    data = query_ok(get, endpoint)
    assert data["columns"] == SORTABLE_COLUMNS
    assert data["rows"] == SORTABLE
