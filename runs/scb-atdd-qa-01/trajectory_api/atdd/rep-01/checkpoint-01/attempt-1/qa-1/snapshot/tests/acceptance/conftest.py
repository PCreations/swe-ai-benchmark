import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRY = os.path.join(ROOT, "trajectory_api.py")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    def __init__(self, host, port):
        self.host = host
        self.port = port

    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=20)
        hdrs = dict(headers or {})
        data = None
        if raw is not None:
            data = raw
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        try:
            try:
                conn.request(method, path, body=data, headers=hdrs)
            except (BrokenPipeError, ConnectionResetError):
                # server may reply early (e.g. 413) and close before reading body
                pass
            resp = conn.getresponse()
            text = resp.read()
            ctype = resp.getheader("Content-Type")
            status = resp.status
        finally:
            conn.close()
        parsed = json.loads(text.decode("utf-8")) if text else None
        return Resp(status, parsed, ctype)

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body=body, **kw)


class Resp:
    def __init__(self, status, json_body, content_type):
        self.status = status
        self.json = json_body
        self.content_type = content_type


def start_server(port, address="127.0.0.1", extra_args=None):
    args = [sys.executable, ENTRY]
    if extra_args is None:
        args += ["--port", str(port), "--address", address]
    else:
        args += extra_args
    proc = subprocess.Popen(
        args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
    )
    holder = {}

    def reader():
        holder["line"] = proc.stdout.readline()

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(15)
    line = holder.get("line")
    if not line:
        proc.kill()
        proc.wait(5)
        raise RuntimeError("server did not print READY line")
    # wait until port accepts connections
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            break
        except OSError:
            time.sleep(0.05)
    return proc, line.strip()


def stop_server(proc):
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)


@pytest.fixture(scope="session")
def server():
    port = _free_port()
    proc, line = start_server(port)
    try:
        yield {"port": port, "line": line, "client": Client("127.0.0.1", port)}
    finally:
        stop_server(proc)


@pytest.fixture
def client(server):
    return server["client"]
