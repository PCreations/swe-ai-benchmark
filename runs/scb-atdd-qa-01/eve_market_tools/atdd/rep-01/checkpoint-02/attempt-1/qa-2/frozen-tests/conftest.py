import csv
import gzip
import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRY = os.path.join(ROOT, "market_tools.py")
SDE_DIR = os.path.join(ROOT, "sde")

PRICE_COLUMNS = [
    "order_id", "duration", "is_buy_order", "issued", "location_id",
    "min_volume", "price", "range", "system_id", "type_id",
    "volume_remain", "volume_total",
]
STATION_COLUMNS = ["location_id", "type", "name"]

# Well known SDE ids
JITA_STATION = 60003760
JITA_SYSTEM = 30000142
PERIMETER_SYSTEM = 30000144
AMARR_STATION = 60008494
AMARR_SYSTEM = 30002187
FORGE = 10000002
DOMAIN = 10000043
TRITANIUM = 34
PYERITE = 35
PLEX = 44992

STARTUP_TIMEOUT = 45.0
REQUEST_TIMEOUT = 20.0


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, base):
        self.base = base

    def request(self, method, path, body=None, params=None, headers=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=body, method=method)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            data = raw
        return status, data

    def get(self, path, params=None):
        return self.request("GET", path, params=params)

    def post_bytes(self, path, body, params=None):
        return self.request(
            "POST", path, body=body, params=params,
            headers={"Content-Type": "application/octet-stream"},
        )

    def upload_prices(self, rows, **params):
        return self.post_bytes("/v1/prices", prices_gz(rows), params=params or None)

    def upload_stations(self, rows):
        return self.post_bytes("/v1/stations", stations_gz(rows))


def _gz_csv(columns, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for r in rows:
        w.writerow([r[c] for c in columns])
    return gzip.compress(buf.getvalue().encode("utf-8"), mtime=0)


def order(order_id, type_id, price, volume, is_buy, location_id=JITA_STATION,
          system_id=JITA_SYSTEM, issued="2025-01-01T00:00:00Z"):
    return {
        "order_id": order_id,
        "duration": 90,
        "is_buy_order": "true" if is_buy else "false",
        "issued": issued,
        "location_id": location_id,
        "min_volume": 1,
        "price": price,
        "range": "region",
        "system_id": system_id,
        "type_id": type_id,
        "volume_remain": volume,
        "volume_total": volume,
    }


def prices_gz(rows, columns=PRICE_COLUMNS):
    return _gz_csv(columns, rows)


def stations_gz(rows, columns=STATION_COLUMNS):
    return _gz_csv(columns, rows)


@pytest.fixture
def server():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "--port", str(port), "--address", "127.0.0.1",
         "--sde", SDE_DIR],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + STARTUP_TIMEOUT
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                ready = True
                break
        except OSError:
            time.sleep(0.1)
    if not ready:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
        pytest.fail("market_tools.py server did not start listening")
    try:
        yield Client(f"http://127.0.0.1:{port}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
