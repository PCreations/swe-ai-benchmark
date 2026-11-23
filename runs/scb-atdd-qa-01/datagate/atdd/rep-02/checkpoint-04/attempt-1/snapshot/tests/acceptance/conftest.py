import http.server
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

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRY = os.path.join(ROOT, "datagate.py")


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _build_files():
    files = {}
    files["/comma.csv"] = (
        b"name,age,score,start\n"
        b"Alice,30,4.5,08:30\n"
        b"Bob,25,3.25,9:15\n"
        b'"Smith, John",-7,0.5,12:00\n'
    )
    files["/semicolon.csv"] = b"city;population;area\nParis;2148000;105.4\nLyon;513000;47.87\n"
    files["/tab.csv"] = b"id\tlabel\tvalue\n1\tfoo\t10\n2\tbar\t20.5\n"
    files["/latin1.csv"] = "nom;ville\nJosé;Besançon\nRenée;Orléans\n".encode("latin-1")
    files["/utf8.csv"] = "nom,ville\nJosé,Besançon\nRenée,Orléans\n".encode("utf-8")
    files["/bom.csv"] = "﻿code,label\nA1,Première\nB2,Deuxième\n".encode("utf-8")
    big = ["n,square,tag"]
    for i in range(1, 151):
        big.append(f"{i},{i * i},t{i}")
    files["/big.csv"] = ("\n".join(big) + "\n").encode("ascii")
    files["/header_only.csv"] = b"a,b,c\n"
    files["/empty.csv"] = b""
    files["/binary.bin"] = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + bytes(range(256)) * 4
    files["/other.csv"] = b"x,y\n1,2\n"
    files["/whitespace.csv"] = b" name ,time\nAlice, 08:30 \nBob,9:15 \n"
    files["/people.csv"] = (
        b"name,age,city\n"
        b"Carol,40,Paris\n"
        b"Alice,30,Lyon\n"
        b"Bob,25,Paris\n"
        b"Dave,30,Nice\n"
        b"Eve,22,Lyon\n"
        b"Frank,30,Paris\n"
    )
    files["/filter.csv"] = (
        b"name,age,city,note\n"
        b"Alice,30,Paris,alpha\n"
        b"alice,45,paris,Alpha beta\n"
        b"Bob,25,Lyon,beta\n"
        b"Carol,n/a,Paris,delta\n"
        b"Dave,40,Nice,gamma alpha\n"
        b"Eve,22.5,Lyon,ALPHA\n"
    )
    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    for fname in sorted(os.listdir(data_dir)):
        with open(os.path.join(data_dir, fname), "rb") as fh:
            files["/" + fname] = fh.read()
    return files


FILES = _build_files()


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/error500":
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = FILES.get(path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="session")
def fixture_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base
    server.shutdown()
    server.server_close()


class Datagate:
    def __init__(self, port, proc):
        self.port = port
        self.proc = proc
        self.base = f"http://127.0.0.1:{port}"

    def get(self, path, params=None):
        url = self.base + path
        if params is not None:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, headers, raw = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, headers, raw = e.code, e.headers, e.read()
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = None
        return status, headers, body

    def request(self, method, path, body=None, headers=None, params=None):
        """Raw request; returns (status, headers, raw_bytes)."""
        url = self.base + path
        if params is not None:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def convert(self, source, **extra):
        params = {"source": source}
        params.update(extra)
        return self.get("/convert", params)


def start_datagate(extra_args=None, port=None):
    port = port or free_port()
    args = [sys.executable, ENTRY, "start", "--port", str(port)]
    if extra_args:
        args += extra_args
    proc = subprocess.Popen(
        args,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return Datagate(port, proc)
        except OSError:
            time.sleep(0.1)
    stop_datagate(proc)
    raise RuntimeError("datagate did not start listening in time")


def stop_datagate(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture(scope="module")
def dg():
    inst = start_datagate(["--address", "127.0.0.1"])
    yield inst
    stop_datagate(inst.proc)
