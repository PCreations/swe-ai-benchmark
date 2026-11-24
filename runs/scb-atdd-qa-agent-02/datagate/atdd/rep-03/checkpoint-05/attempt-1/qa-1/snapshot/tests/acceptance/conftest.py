import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import sheetgen

ROOT = Path(__file__).resolve().parents[2]
DATAGATE = ROOT / "datagate.py"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _rows(n):
    return "".join(f"{i},item{i}\n" for i in range(1, n + 1))


FILES = {
    "/comma.csv": b"name,age,score\nalice,30,1.5\nbob,25,2.75\n",
    "/semicolon.csv": b"city;population;area\nParis;2148000;105.4\nLyon;513000;47.87\n",
    "/tab.csv": b"id\tlabel\tvalue\n1\tfirst\t10\n2\tsecond\t20\n",
    "/types.csv": (
        b"label,count,ratio,neg,start,alt,noon\n"
        b"alpha,42,3.14,-7,08:30,9:15,12:00\n"
        b"beta,0,0.5,-2.5,17:45,7:05,23:59\n"
    ),
    "/quoted.csv": b'name,comment\n"Smith, John","said ""hi"""\nplain,text\n',
    "/order.csv": b"zeta,alpha,mid\nz1,a1,m1\nz2,a2,m2\nz3,a3,m3\n",
    "/many.csv": ("n,label\n" + _rows(150)).encode(),
    "/few.csv": ("n,label\n" + _rows(5)).encode(),
    "/utf8.csv": "name,city\nJosé,Zürich\nRenée,Köln\n".encode("utf-8"),
    "/utf8bom.csv": "﻿name,city\nJosé,Zürich\n".encode("utf-8"),
    "/latin1.csv": "name,city\nJosé,Zürich\nRenée,Köln\n".encode("latin-1"),
    "/headeronly.csv": b"a,b,c\n",
    "/empty.csv": b"",
    "/other.csv": b"x,y\n1,2\n",
    # QA round 1: whitespace must never be trimmed from headers or text.
    "/wsheader.csv": b" name ,time\nAlice, 08:30 \nBob,09:15\n",
    "/wsheader_semicolon.csv": b"  city ;zone ; code\nParis; Europe ;75\n",
    "/wsnumber.csv": b"id , label\n 7 , x \n",
    # QA round (checkpoint 2): rowid is the source-file row number (header = row 1).
    "/people.csv": (
        b"name,age,city\n"
        b"Alice,30,Portland\n"
        b"Bob,25,Seattle\n"
        b"Charlie,35,Portland\n"
        b"Diana,25,Austin\n"
        b"Eve,30,Seattle\n"
    ),
    # Checkpoint 3: column-level filtering fixture.
    "/filter.csv": (
        b"name,age,city,note\n"
        b"Alice,30,Portland,likes Tea\n"
        b"Bob,25,Seattle,coffee\n"
        b"alice,40,portland,tea\n"
        b"Carol,abc,Portland,Tea\n"
        b"Dave,25.5,Austin,Tea time\n"
        b"Eve,,Seattle,water\n"
    ),
    # Checkpoint 2: sorting / pagination fixtures.
    "/sort.csv": (
        b"name,score,city\n"
        b"carol,3,Paris\n"
        b"alice,1,Lyon\n"
        b"bob,3,Berlin\n"
        b"dave,2,Paris\n"
        b"erin,1,Oslo\n"
    ),
}

# Checkpoint 4: spreadsheet fixtures (generated deterministically).
FILES.update(sheetgen.fixtures())


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/servererror.csv":
            body = b"boom"
            self.send_response(500)
        elif path in FILES:
            body = FILES[path]
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
        else:
            body = b"not found"
            self.send_response(404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="session")
def files_base():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


class Datagate:
    def __init__(self, port):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"

    def request(self, path, params=None, method="GET", headers=None):
        url = self.base + path
        if params is not None:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, hdrs, body = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, hdrs, body = e.code, e.headers, e.read()
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except ValueError:
            data = None
        return status, hdrs, data

    def convert(self, params):
        return self.request("/convert", params)


def start_datagate():
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, Datagate(port)
        except OSError:
            time.sleep(0.1)
    proc.kill()
    proc.wait(timeout=10)
    raise RuntimeError("datagate did not start listening in time")


def stop_datagate(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture(scope="session")
def dg():
    proc, client = start_datagate()
    yield client
    stop_datagate(proc)

# QA round 1 (checkpoint 4): spreadsheets with an invalid charset must be accepted.
QA_CHARSET_SHEET = [["c1", "c2", "c3"], ["a1", "b1", "z"], ["a2", "b2", "a"]]
FILES.update({
    "/qa_charset.xlsx": sheetgen.build_xlsx([("Sheet1", QA_CHARSET_SHEET)]),
    "/qa_charset.xls": sheetgen.build_xls([("Sheet1", QA_CHARSET_SHEET)]),
    "/qa_charset.csv": b"c1,c2,c3\na1,b1,z\na2,b2,a\n",
})
