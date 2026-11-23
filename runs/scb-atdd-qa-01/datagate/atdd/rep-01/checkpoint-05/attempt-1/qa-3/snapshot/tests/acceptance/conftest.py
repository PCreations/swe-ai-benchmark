"""Shared fixtures for datagate acceptance tests.

Only the public interface is used: ``python datagate.py start ...`` and HTTP.
CSV sources are served by a local in-process HTTP server (no external network).
"""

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

import pytest

import spreadsheets

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRY = os.path.join(ROOT, "datagate.py")
HTTP_TIMEOUT = 20
STARTUP_TIMEOUT = 20


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# --------------------------------------------------------------------------
# Local CSV source server
# --------------------------------------------------------------------------

def _rows(n):
    lines = ["id,label"]
    for i in range(1, n + 1):
        lines.append(f"{i},row{i}")
    return ("\n".join(lines) + "\n").encode("utf-8")


SOURCES = {
    "/comma.csv": b"name,age,city\nAlice,30,Paris\nBob,25,Lyon\n",
    "/semicolon.csv": b"name;age;city\nAlice;30;Paris\nBob;25;Lyon\n",
    "/tab.csv": b"name\tage\tcity\nAlice\t30\tParis\nBob\t25\tLyon\n",
    "/order.csv": b"zeta,alpha,mid\nz1,a1,m1\nz2,a2,m2\nz3,a3,m3\n",
    "/types.csv": (
        b"label,count,price,neg,start\n"
        b"apple,42,3.5,-7,08:30\n"
        b"pear,0,10.25,-1,9:15\n"
        b"plum,1000,0.5,-100,12:00\n"
    ),
    "/quoted.csv": b'name,note\n"Smith, John","said ""hi"""\nJane,plain\n',
    "/rows150.csv": _rows(150),
    "/rows100.csv": _rows(100),
    "/rows3.csv": _rows(3),
    "/same.csv": b"a,b\n1,2\n",
    "/other.csv": b"a,b\n3,4\n",
    "/restart.csv": b"a,b\n5,6\n",
    "/utf8.csv": "nom,ville\nRené,Besançon\nZoë,Orléans\nJürgen,Köln\n".encode("utf-8"),
    "/utf8bom.csv": b"\xef\xbb\xbf" + "id,ville\n1,Besançon\n2,Orléans\n".encode("utf-8"),
    "/latin1.csv": "nom;ville\nRené;Besançon\nZoë;Orléans\n".encode("latin-1"),
    "/header_only.csv": b"name,age,city\n",
    "/empty.csv": b"",
    "/binary.bin": b"\x89PNG\r\x1a\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x06\x00\x00\x00\x1f\xf3\xffa",
    "/cors.csv": b"x,y\n1,2\n",
    "/whitespace.csv": b" name ,time\nAlice, 08:30\nBob,9:15 \n",
    "/whitespace_semi.csv": b" name ; time \nAlice; 08:30 \n",
    "/people.csv": (
        b"name,score,city\n"
        b"Dave,30,Paris\n"
        b"Bob,9,Lyon\n"
        b"Eve,20,Nice\n"
        b"Alice,20,Lyon\n"
        b"Carl,9,Paris\n"
    ),
    "/filter.csv": (
        b"name,score,city,tag\n"
        b"Dave,30,Paris,red\n"
        b"Bob,9,Lyon,Blue\n"
        b"Eve,20,Nice,blue\n"
        b"Alice,20.5,Lyon,green\n"
        b"Carl,-3,Paris,\n"
        b"Bobby,n/a,Lyon,blue\n"
    ),
    # Spreadsheet sources (checkpoint 4).
    "/book.xlsx": spreadsheets.XLSX_BOOK,
    "/book.xls": spreadsheets.XLS_BOOK,
    "/header_only.xlsx": spreadsheets.XLSX_HEADER_ONLY,
    "/header_only.xls": spreadsheets.XLS_HEADER_ONLY,
    "/empty_first.xlsx": spreadsheets.XLSX_EMPTY_FIRST,
    "/empty_first.xls": spreadsheets.XLS_EMPTY_FIRST,
    "/notasheet.xlsx": spreadsheets.PLAIN_ZIP,
}


class _SourceHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path == "/error500":
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"boom")
            return
        body = SOURCES.get(path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "9")
            self.end_headers()
            self.wfile.write(b"not found")
            return
        self.send_response(200)
        # Deliberately no charset in content-type: decoding must come from
        # the ``charset`` query parameter or content detection.
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def source_base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SourceHandler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


# --------------------------------------------------------------------------
# datagate process
# --------------------------------------------------------------------------

class DatagateProcess:
    def __init__(self):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = subprocess.Popen(
            [sys.executable, ENTRY, "start", "--port", str(self.port),
             "--address", "127.0.0.1"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"datagate exited early with code {self.proc.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("datagate did not start listening in time")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)


@pytest.fixture(scope="session")
def datagate():
    p = DatagateProcess()
    try:
        yield p
    finally:
        p.stop()


@pytest.fixture
def start_datagate():
    started = []

    def _start():
        p = DatagateProcess()
        started.append(p)
        return p

    yield _start
    for p in started:
        p.stop()


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

class Response:
    def __init__(self, status, headers, raw):
        self.status = status
        self.headers = headers
        self.raw = raw

    def json(self):
        return json.loads(self.raw.decode("utf-8"))


def http_get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return Response(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        finally:
            e.close()
        return Response(e.code, e.headers, raw)


def convert(base, source=None, charset=None, extra=None):
    params = {}
    if source is not None:
        params["source"] = source
    if charset is not None:
        params["charset"] = charset
    if extra:
        params.update(extra)
    qs = urllib.parse.urlencode(params)
    return http_get(f"{base}/convert" + (f"?{qs}" if qs else ""))
