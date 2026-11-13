"""Helpers shared by the profit endpoint acceptance tests."""

import datetime as dt
import json

from conftest import make_csv_gz

VOLUME_COLUMNS = [
    "date",
    "region_id",
    "type_id",
    "average",
    "highest",
    "lowest",
    "count",
    "volume",
]

# Effective timestamp used by the fixtures (latest "issued" in uploads).
T = dt.datetime(2025, 11, 30, 12, 0, 0, tzinfo=dt.timezone.utc)
DAYS = [dt.date(2025, 11, 1) + dt.timedelta(days=i) for i in range(30)]


def ago(**kw):
    """ISO timestamp `kw` (timedelta kwargs) before the effective timestamp."""
    return (T - dt.timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")


def history_rows(region_id, type_id, average, volume, days=None):
    rows = []
    for d in days if days is not None else DAYS:
        rows.append(
            [d.isoformat(), region_id, type_id, average, average, average, 10, volume]
        )
    return rows


def volumes_gz(rows):
    return make_csv_gz(VOLUME_COLUMNS, rows)


def post_json(server, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    return server.request("POST", path, data=json.dumps(payload).encode(), headers=h)
