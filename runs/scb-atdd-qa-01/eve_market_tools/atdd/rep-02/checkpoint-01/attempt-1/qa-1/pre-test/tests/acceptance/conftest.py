"""Shared fixtures for acceptance tests of market_tools.py (black-box via HTTP)."""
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
SDE_DIR = os.path.join(ROOT, "sde")
ENTRY = os.path.join(ROOT, "market_tools.py")

STARTUP_TIMEOUT = 45.0
REQUEST_TIMEOUT = 20.0

# Well-known station / system ids from the SDE
JITA_STATION = 60003760
JITA_SYSTEM = 30000142
PERIMETER_STATION = 60000358  # Perimeter VI - Ytiri Storage
PERIMETER_SYSTEM = 30000144
AMARR_STATION = 60008494
AMARR_SYSTEM = 30002187
FORGE = 10000002

ORDER_COLUMNS = [
    "order_id", "duration", "is_buy_order", "issued", "location_id",
    "min_volume", "price", "range", "system_id", "type_id",
    "volume_remain", "volume_total",
]
STATION_COLUMNS = ["location_id", "type", "name"]


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Response:
    def __init__(self, status, body):
        self.status = status
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class Client:
    def __init__(self, base):
        self.base = base

    def request(self, method, path, params=None, data=None, headers=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=data, method=method)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
                return Response(r.status, r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, e.read())

    def get(self, path, params=None):
        return self.request("GET", path, params=params)

    def post_bytes(self, path, data, params=None):
        return self.request(
            "POST", path, params=params, data=data,
            headers={"Content-Type": "application/octet-stream"},
        )

    def upload_orders(self, rows, **params):
        return self.post_bytes("/v1/prices", orders_gz(rows), params=params or None)

    def upload_stations(self, rows):
        return self.post_bytes("/v1/stations", stations_gz(rows))


def _gz_csv(columns, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for r in rows:
        w.writerow([r[c] for c in columns])
    return gzip.compress(buf.getvalue().encode("utf-8"), mtime=0)


def order(order_id, type_id, is_buy, price, volume, location_id=JITA_STATION,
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


def orders_gz(rows):
    return _gz_csv(ORDER_COLUMNS, rows)


def stations_gz(rows):
    return _gz_csv(STATION_COLUMNS, rows)


@pytest.fixture
def server():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "--port", str(port), "--address", "127.0.0.1",
         "--sde", SDE_DIR],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while True:
            if proc.poll() is not None:
                pytest.fail("server exited during startup with code %s" % proc.returncode)
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    pytest.fail("server did not start listening in time")
                time.sleep(0.2)
        yield Client("http://127.0.0.1:%d" % port)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
