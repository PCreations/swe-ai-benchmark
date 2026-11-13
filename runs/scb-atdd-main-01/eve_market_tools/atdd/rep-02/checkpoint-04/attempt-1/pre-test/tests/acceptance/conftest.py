"""Shared fixtures for the market_tools acceptance tests.

The program is exercised only through its public interface: it is launched as
``python market_tools.py --port P --address 127.0.0.1 --sde <dir>`` and driven
over HTTP using the standard library.
"""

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
STATION_COLUMNS = ["location_id", "type", "name"]

STARTUP_TIMEOUT = 45.0
REQUEST_TIMEOUT = 20.0

# Well-known IDs from the SDE
JITA_STATION = 60003760
JITA_SYSTEM = 30000142
PERIMETER_SYSTEM = 30000144
AMARR_STATION = 60008494
AMARR_SYSTEM = 30002187
RENS_STATION = 60004588
RENS_SYSTEM = 30002510
THE_FORGE = 10000002
DOMAIN = 10000043
HEIMATAR = 10000030


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self):
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = None
        self._log = None

    def start(self):
        self._log = open(os.devnull, "wb")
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
            stdout=self._log,
            stderr=self._log,
        )
        deadline = time.monotonic() + STARTUP_TIMEOUT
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
        raise RuntimeError("server did not start listening in time")

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        if self._log is not None:
            self._log.close()
            self._log = None

    def request(self, method, path, params=None, body=None, headers=None):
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

    def post_bytes(self, path, payload, params=None):
        return self.request(
            "POST",
            path,
            params=params,
            body=payload,
            headers={"Content-Type": "application/octet-stream"},
        )

    def upload_prices(self, rows, **params):
        return self.post_bytes("/v1/prices", gz_csv(PRICE_COLUMNS, rows), params)

    def upload_stations(self, rows):
        return self.post_bytes("/v1/stations", gz_csv(STATION_COLUMNS, rows))


def gz_csv(columns, rows):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        if isinstance(row, dict):
            writer.writerow([row[c] for c in columns])
        else:
            writer.writerow(row)
    return gzip.compress(buf.getvalue().encode("utf-8"), mtime=0)


def order(
    order_id,
    type_id,
    price,
    volume,
    is_buy,
    location_id,
    system_id,
    issued="2024-01-01T00:00:00Z",
):
    return {
        "order_id": order_id,
        "duration": 90,
        "is_buy_order": "true" if is_buy else "false",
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


# --------------------------------------------------------------------------
# Datasets
# --------------------------------------------------------------------------
PERIMETER_STRUCTURE = 1030000000001
PERIMETER_STRUCTURE_NAME = "Perimeter - Test Trade Hub"
UNKNOWN_LOCATION = 1040000000002


def forge_orders():
    """The Forge: Jita station is the hub; a structure and an unknown location."""
    J, JS = JITA_STATION, JITA_SYSTEM
    P, PS = PERIMETER_STRUCTURE, PERIMETER_SYSTEM
    return [
        # Tritanium (34) at Jita
        order(101, 34, 5.0, 1_000_000_000, False, J, JS),
        order(102, 34, 6.0, 500_000_000, False, J, JS),
        order(103, 34, 60.0, 1_000_000, False, J, JS),  # outlier (> 10x 5.0)
        order(104, 34, 4.0, 1_000_000_000, True, J, JS),
        order(105, 34, 0.3, 10_000_000, True, J, JS),  # outlier (< 10% of 4.0)
        # Pyerite (35) at Jita
        order(106, 35, 10.0, 200_000_000, False, J, JS),
        order(107, 35, 8.0, 125_000_000, True, J, JS),
        # Perimeter structure
        order(108, 34, 4.5, 100_000_000, False, P, PS),
        order(109, 36, 20.0, 10_000_000, False, P, PS),
        # Unknown location in Perimeter
        order(110, 34, 5.5, 20_000_000, False, UNKNOWN_LOCATION, PS),
    ]


def domain_orders():
    """Domain: everything at the Amarr hub station."""
    A, AS = AMARR_STATION, AMARR_SYSTEM
    return [
        # Tritanium (34)
        order(201, 34, 5.0, 1_000_000_000, False, A, AS),
        order(202, 34, 5.0, 500_000_000, False, A, AS),
        order(203, 34, 100.0, 1_000_000_000, False, A, AS),  # outlier
        order(204, 34, 4.0, 1_000_000_000, True, A, AS),
        order(205, 34, 0.2, 1_000_000_000, True, A, AS),  # outlier
        # Pyerite (35)
        order(206, 35, 10.0, 123_456_789, False, A, AS),
        order(207, 35, 8.0, 100_000_000, True, A, AS),
        # Mexallon (36) -- detailed stats / 5pct dataset
        order(301, 36, 100.0, 10, False, A, AS),
        order(302, 36, 110.0, 10, False, A, AS),
        order(303, 36, 120.0, 380, False, A, AS),
        order(304, 36, 1500.0, 1000, False, A, AS),  # outlier (> 1000)
        order(305, 36, 10.0, 100, True, A, AS),
        order(306, 36, 9.0, 50, True, A, AS),
        order(307, 36, 8.0, 350, True, A, AS),
        order(308, 36, 0.5, 1000, True, A, AS),  # outlier (< 1.0)
    ]


@pytest.fixture(scope="session")
def loaded_server():
    """Server with The Forge data in 'jita' and Domain data in 'amarr'."""
    srv = Server().start()
    try:
        status, body = srv.upload_stations(
            [[PERIMETER_STRUCTURE, "Structure", PERIMETER_STRUCTURE_NAME]]
        )
        assert status == 200, body
        status, body = srv.upload_prices(forge_orders(), market="jita")
        assert status == 200, body
        status, body = srv.upload_prices(domain_orders(), market="amarr")
        assert status == 200, body
        yield srv
    finally:
        srv.stop()


@pytest.fixture(scope="module")
def fresh_server():
    srv = Server().start()
    try:
        yield srv
    finally:
        srv.stop()
