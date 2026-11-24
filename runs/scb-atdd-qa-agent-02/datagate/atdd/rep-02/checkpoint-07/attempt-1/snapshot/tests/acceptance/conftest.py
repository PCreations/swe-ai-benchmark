"""Shared fixtures for datagate acceptance tests.

A local HTTP file server (127.0.0.1, ephemeral port) serves fixed CSV
payloads so tests never touch the real network. The datagate server is
started as a subprocess via its public CLI.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from spreadsheets import (EMPTY_FIRST_XLSX, HEADER_ONLY_XLS, HEADER_ONLY_XLSX,
                          LETTERS_XLS, LETTERS_XLSX, STAFF_XLS, STAFF_XLSX)

ROOT = Path(__file__).resolve().parents[2]
DATAGATE = ROOT / "datagate.py"


def _many_rows_csv():
    lines = ["idx,label"]
    for i in range(1, 251):
        lines.append(f"{i},row{i}")
    return ("\n".join(lines) + "\n").encode("utf-8")


FILES = {
    "/comma.csv": (
        "name,age,score,city\n"
        "Alice,30,88.5,Paris\n"
        "Bob,25,92.25,Berlin\n"
        "Carol,41,70,Madrid\n"
    ).encode("utf-8"),
    "/semicolon.csv": (
        "product;qty;price\n"
        "apple;3;1.5\n"
        "pear;10;0.75\n"
    ).encode("utf-8"),
    "/tab.tsv": (
        "id\tcolor\tweight\n"
        "1\tred\t2.5\n"
        "2\tblue\t4\n"
    ).encode("utf-8"),
    "/times.csv": (
        "event,start,end,room\n"
        "standup,08:30,9:15,12\n"
        "lunch,12:00,13:00,7\n"
    ).encode("utf-8"),
    "/quoted.csv": (
        'name,note,n\n'
        '"Smith, John","said ""hi""",1\n'
        'Doe,plain,2\n'
    ).encode("utf-8"),
    "/utf8.csv": (
        "ville,habitants\n"
        "Zürich,421878\n"
        "Café-sur-Mer,1200\n"
        "Ærøskøbing,950\n"
    ).encode("utf-8"),
    "/utf8bom.csv": b"\xef\xbb\xbf" + "col_a,col_b\nx,1\ny,2\n".encode("utf-8"),
    "/latin1.csv": (
        "nom,valeur\n"
        "café,1\n"
        "crème brûlée,2\n"
        "garçon,3\n"
    ).encode("latin-1"),
    "/many.csv": _many_rows_csv(),
    "/headeronly.csv": b"a,b,c\n",
    "/empty.csv": b"",
    "/same.csv": "k,v\na,1\n".encode("utf-8"),
    "/other.csv": "k,v\nb,2\n".encode("utf-8"),
    # QA round 1: header cells must be stored verbatim (no trimming).
    "/spaced_header.csv": b" name ,time\nAlice, 08:30 \nBob,09:15\n",
    "/spaced_header_bom.csv": b"\xef\xbb\xbf" + b" a ,b \nx,1\n",
    # Checkpoint 2: sorting fixture with ties in "points" (for stability).
    "/players.csv": (
        "name,team,points\n"
        "dave,b,10\n"
        "alice,a,30\n"
        "carol,b,20\n"
        "bob,a,10\n"
        "erin,c,30\n"
    ).encode("utf-8"),
    # QA round 1 (checkpoint 2): rowid is the source-file row number.
    "/people.csv": (
        "name,age,city\n"
        "Alice,30,Portland\n"
        "Bob,25,Seattle\n"
        "Charlie,35,Portland\n"
        "Diana,25,Austin\n"
        "Eve,30,Seattle\n"
    ).encode("utf-8"),
    # Checkpoint 3: filtering fixture with non-numeric values in "price".
    "/inventory.csv": (
        "item,price,tag,Tag\n"
        "Widget,5,blue,X\n"
        "gadget,12.5,Blue,Y\n"
        "Gizmo,n/a,red,X\n"
        "widget pro,20,blue,Z\n"
        "Doohickey,,green,Y\n"
        "Thing,-3,blue,X\n"
    ).encode("utf-8"),
    # Checkpoint 4: spreadsheet sources (first sheet only is ingested).
    "/staff.xlsx": STAFF_XLSX,
    "/staff.xls": STAFF_XLS,
    "/headeronly.xlsx": HEADER_ONLY_XLSX,
    "/headeronly.xls": HEADER_ONLY_XLS,
    "/emptyfirst.xlsx": EMPTY_FIRST_XLSX,
    # QA round 1 (checkpoint 4): all-text workbook used for charset tests.
    "/letters.xlsx": LETTERS_XLSX,
    "/letters.xls": LETTERS_XLS,
    "/garbage.bin": b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4,
}

CONTENT_TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".bin": "application/octet-stream",
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/error500":
            body = b"internal error"
            self.send_response(500)
        elif path in FILES:
            body = FILES[path]
            self.send_response(200)
            ext = "." + path.rsplit(".", 1)[-1]
            self.send_header("Content-Type", CONTENT_TYPES.get(ext, "text/csv"))
        else:
            body = b"not found"
            self.send_response(404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def file_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def closed_port():
    return _free_port()


@pytest.fixture(scope="session")
def datagate():
    port = _free_port()
    env = dict(os.environ)
    env.pop("HTTP_PROXY", None)
    env.pop("http_proxy", None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    proc = subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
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
        proc.kill()
        proc.wait(timeout=10)
        pytest.fail("datagate server did not start")
    yield base
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def http_get(url, headers=None, method="GET", data=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with _opener.open(req, timeout=30) as r:
            return Response(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, e.headers, e.read())


@pytest.fixture
def get():
    return http_get


BOUNDARY = "----datagateTestBoundary7MA4YWxkTrZu0gW"


def multipart_body(fields, boundary=BOUNDARY):
    """fields: list of (name, filename-or-None, bytes, content_type-or-None)."""
    out = []
    for name, filename, payload, ctype in fields:
        out.append(f"--{boundary}\r\n".encode())
        disp = f'Content-Disposition: form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out.append((disp + "\r\n").encode())
        if ctype:
            out.append(f"Content-Type: {ctype}\r\n".encode())
        out.append(b"\r\n" + payload + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out)


def http_post(url, body, content_type):
    headers = {"Content-Length": str(len(body))}
    if content_type is not None:
        headers["Content-Type"] = content_type
    return http_get(url, headers=headers, method="POST", data=body)


def upload(base, fields, boundary=BOUNDARY):
    return http_post(base + "/upload", multipart_body(fields, boundary),
                     f"multipart/form-data; boundary={boundary}")
