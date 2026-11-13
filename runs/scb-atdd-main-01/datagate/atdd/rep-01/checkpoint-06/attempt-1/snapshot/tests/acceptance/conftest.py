import functools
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
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "datagate.py"

PROXY_VARS = [
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "ftp_proxy",
]


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _files():
    files = {}
    files["comma.csv"] = (
        "name,age,score,start\n"
        "Alice,30,88.5,08:30\n"
        "Bob,25,92.25,9:15\n"
        "Carol,41,-3.5,12:00\n"
    ).encode("utf-8")
    files["semicolon.csv"] = (
        "city;population;area\n"
        "Paris;2148000;105.4\n"
        "Lyon;513000;47.87\n"
    ).encode("utf-8")
    files["tab.tsv"] = (
        "id\tlabel\tvalue\n"
        "1\tfirst\t10\n"
        "2\tsecond\t20\n"
    ).encode("utf-8")
    files["quoted.csv"] = (
        'person,city\n'
        '"Smith, John",Boston\n'
        '"Doe, Jane","New York, NY"\n'
    ).encode("utf-8")
    files["utf8.csv"] = (
        "nom,ville,note\n"
        "Zoë,Besançon,1\n"
        "Jérôme,Orléans,2\n"
        "Ågot,Tromsø,3\n"
        "Müller,Köln,4\n"
    ).encode("utf-8")
    files["latin1.csv"] = (
        "nom,ville\n"
        "Zoé,Besançon\n"
        "Jérôme,Orléans\n"
    ).encode("latin-1")
    rows = ["n,square,tag"] + [f"{i},{i * i},row{i}" for i in range(1, 151)]
    files["big.csv"] = ("\n".join(rows) + "\n").encode("utf-8")
    files["small.csv"] = "a,b\n1,2\n".encode("utf-8")
    files["small2.csv"] = "x,y\nfoo,bar\n".encode("utf-8")
    files["header_only.csv"] = "a,b,c\n".encode("utf-8")
    files["empty.csv"] = b""
    files["sortme.csv"] = (
        "id,name,grp,score\n"
        "1,delta,b,3.5\n"
        "2,alpha,a,1.0\n"
        "3,charlie,b,2.25\n"
        "4,bravo,a,4.0\n"
        "5,echo,b,0.5\n"
    ).encode("utf-8")
    files["filterme.csv"] = (
        "id,name,city,price,qty,Name\n"
        "1,apple,Paris,1.5,10,A\n"
        "2,Apricot,Lyon,n/a,5,B\n"
        "3,banana,Paris,0.25,,C\n"
        "4,cherry,Nice,3,20,D\n"
        "5,pineapple,Lyon,2.75,15,E\n"
        "6,grape,paris,-1,abc,F\n"
        "7,Saint Apple,Saint Malo,1.5,10,G\n"
    ).encode("utf-8")
    # Binary content that is neither CSV text nor a spreadsheet.
    files["image.png"] = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    files["fake.xlsx"] = b"\x00\x01\x02\x03not a real workbook\x00\xff\xfe"
    return files


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/error500"):
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"boom")
            return
        return super().do_GET()


@pytest.fixture(scope="session")
def file_server(tmp_path_factory):
    d = tmp_path_factory.mktemp("csvdata")
    for name, data in _files().items():
        (d / name).write_bytes(data)
    data_dir = Path(__file__).resolve().parent / "data"
    if data_dir.is_dir():
        for f in sorted(data_dir.iterdir()):
            if f.is_file():
                (d / f.name).write_bytes(f.read_bytes())
    handler = functools.partial(_Handler, directory=str(d))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base
    srv.shutdown()
    srv.server_close()


def _clean_env():
    env = dict(os.environ)
    for v in PROXY_VARS:
        env.pop(v, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    return env


def start_server(port, address="127.0.0.1", timeout=20.0):
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", address],
        cwd=str(ROOT),
        env=_clean_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection((address, port), timeout=0.5):
                return proc
        except OSError:
            time.sleep(0.1)
    stop_server(proc)
    raise RuntimeError("datagate did not start listening in time")


def stop_server(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.fixture(scope="session")
def server():
    port = free_port()
    proc = start_server(port)
    yield f"http://127.0.0.1:{port}"
    stop_server(proc)


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Resp:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def http_get(url, headers=None, method="GET", timeout=30):
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with _opener.open(req, timeout=timeout) as r:
            return Resp(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        return Resp(e.code, e.headers, e.read())


@pytest.fixture
def get():
    return http_get


@pytest.fixture
def convert(server):
    def _convert(source=None, charset=None):
        params = {}
        if source is not None:
            params["source"] = source
        if charset is not None:
            params["charset"] = charset
        qs = urllib.parse.urlencode(params)
        url = f"{server}/convert" + (f"?{qs}" if qs else "")
        return http_get(url)
    return _convert


@pytest.fixture
def load(server, convert):
    """Convert a source and return the dataset JSON."""
    def _load(source, charset=None):
        r = convert(source, charset)
        assert r.status == 200, r.body
        body = r.json()
        assert body["ok"] is True
        d = http_get(server + body["endpoint"])
        assert d.status == 200, d.body
        return d.json()
    return _load
