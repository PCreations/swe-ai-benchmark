"""Shared helpers for acceptance tests: start the server as a subprocess and
talk to it over HTTP using only the standard library."""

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
import urllib.request

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SDE_DIR = os.path.join(ROOT, "sde")
ENTRY = os.path.join(ROOT, "market_tools.py")

PRICE_COLUMNS = [
    "order_id",
    "duration",
    "is_buy_order",
    "issued",
    "location_id",
    "min_volume",
    "price",
    "range",
    "system_id",
    "type_id",
    "volume_remain",
    "volume_total",
]

# Hub stations / systems / regions (from the SDE)
JITA_STATION, JITA_SYSTEM, FORGE = 60003760, 30000142, 10000002
PERIMETER_STATION, PERIMETER_SYSTEM = 60000358, 30000144
AMARR_STATION, AMARR_SYSTEM, DOMAIN = 60008494, 30002187, 10000043
DODIXIE_STATION, DODIXIE_SYSTEM, SINQ = 60011866, 30002659, 10000032
RENS_STATION, RENS_SYSTEM, HEIMATAR = 60004588, 30002510, 10000030
HEK_STATION, HEK_SYSTEM, METROPOLIS = 60005686, 30002053, 10000042

TRITANIUM, PYERITE, PLEX = 34, 35, 44992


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


class Server:
    def __init__(self):
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = None

    def start(self, timeout=50.0):
        self.proc = subprocess.Popen(
            [
                sys.executable,
                ENTRY,
                "--port",
                str(self.port),
                "--address",
                "127.0.0.1",
                "--sde",
                SDE_DIR,
            ],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"server exited early with code {self.proc.returncode}"
                )
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    return self
            except OSError:
                time.sleep(0.2)
        self.stop()
        raise RuntimeError("server did not start in time")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)

    def request(self, method, path, data=None, headers=None, timeout=30):
        req = urllib.request.Request(
            self.base + path, data=data, method=method, headers=headers or {}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return Response(resp.status, resp.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, e.read())

    def get(self, path):
        return self.request("GET", path)

    def post_bytes(self, path, data):
        return self.request(
            "POST",
            path,
            data=data,
            headers={"Content-Type": "application/octet-stream"},
        )


def make_csv_gz(columns, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for r in rows:
        w.writerow(r)
    return gzip.compress(buf.getvalue().encode("utf-8"), mtime=0)


def order(
    order_id,
    type_id,
    price,
    volume,
    is_buy,
    location_id,
    system_id,
    issued="2025-01-01T12:00:00Z",
):
    return {
        "order_id": order_id,
        "duration": 90,
        "is_buy_order": "True" if is_buy else "False",
        "issued": issued,
        "location_id": location_id,
        "min_volume": 1,
        "price": price,
        "range": "region" if is_buy else "station",
        "system_id": system_id,
        "type_id": type_id,
        "volume_remain": volume,
        "volume_total": volume,
    }


def prices_gz(orders):
    return make_csv_gz(PRICE_COLUMNS, [[o[c] for c in PRICE_COLUMNS] for o in orders])


@pytest.fixture
def make_server():
    servers = []

    def _make():
        s = Server().start()
        servers.append(s)
        return s

    yield _make
    for s in servers:
        s.stop()
