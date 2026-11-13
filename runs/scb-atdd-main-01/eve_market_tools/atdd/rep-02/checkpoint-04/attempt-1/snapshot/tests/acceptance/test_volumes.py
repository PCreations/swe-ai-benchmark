"""POST /v1/volumes -- history ingestion."""

from conftest import Server
from profit_common import MULTI_S, RADIO_S, history_rows, upload_volumes


def test_volume_upload_reports_row_count():
    srv = Server().start()
    try:
        rows = history_rows(RADIO_S, 12000, 100) + history_rows(
            MULTI_S, 500, 10, days=range(5)
        )
        status, body = upload_volumes(srv, rows)
        assert status == 200, body
        assert body == {"status": "VOLUME_UPDATED", "count": 35}
    finally:
        srv.stop()


def test_volume_upload_with_missing_days_counts_given_rows():
    srv = Server().start()
    try:
        status, body = upload_volumes(srv, history_rows(RADIO_S, 1, 1, days=[0, 3]))
        assert status == 200, body
        assert body == {"status": "VOLUME_UPDATED", "count": 2}
    finally:
        srv.stop()
