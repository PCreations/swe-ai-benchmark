"""Shared helpers for the profit-finding endpoint tests."""

import datetime as dt
import json

from conftest import JITA_STATION, JITA_SYSTEM, THE_FORGE, gz_csv, order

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

# Effective timestamp used by the datasets (latest issued order in the upload).
EFFECTIVE = dt.datetime(2025, 12, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
LAST_DAY = dt.date(2025, 12, 1)

# SDE type ids / names
TRIT, PYE = 34, 35
RADIO_S, MULTI_S, RADIO_M = 239, 246, 247
SHIELD_EXT = 377
ANTIMATTER_S = 222
VELDSPAR = 1230

PERIMETER_NPC_STATION = 60000358
PERIMETER_NPC_NAME = "Perimeter VI - Ytiri Storage"
PERIMETER_SYSTEM = 30000144
GEKUTAMI_STATION = 60000274  # 7 jumps from Jita
GEKUTAMI_SYSTEM = 30000149


def ago(minutes):
    t = EFFECTIVE - dt.timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def jita(oid, tid, price, vol, is_buy, minutes_ago=600):
    return order(oid, tid, price, vol, is_buy, JITA_STATION, JITA_SYSTEM,
                 issued=ago(minutes_ago))


def anchor_order(oid=999999):
    """An unrelated order that defines the effective timestamp."""
    return jita(oid, TRIT, 4.0, 1000, True, minutes_ago=0)


def history_rows(type_id, average, volume, days=None, region_id=THE_FORGE):
    """Daily history rows. ``days`` are offsets back from LAST_DAY (0..29)."""
    if days is None:
        days = range(30)
    rows = []
    for off in sorted(days, reverse=True):
        d = LAST_DAY - dt.timedelta(days=off)
        rows.append([d.isoformat(), region_id, type_id, average, average,
                     average, 10, volume])
    return rows


def upload_volumes(srv, rows):
    return srv.post_bytes("/v1/volumes", gz_csv(VOLUME_COLUMNS, rows))


def post_json(srv, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return srv.request("POST", path, body=json.dumps(payload).encode("utf-8"),
                       headers=h)
