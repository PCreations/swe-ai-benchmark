import copy
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRY = os.path.join(ROOT, "trajectory_api.py")
START_TIMEOUT = 20.0
REQ_TIMEOUT = 20.0


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.raw = body
        try:
            self.json = json.loads(body.decode("utf-8")) if body else None
        except Exception:
            self.json = None

    @property
    def content_type(self):
        return self.headers.get("content-type", "")


class Server:
    def __init__(self, proc, host, port, ready_line):
        self.proc = proc
        self.host = host
        self.port = port
        self.ready_line = ready_line

    def request(self, method, path, body=None, headers=None, params=None):
        if params:
            path = path + "?" + urllib.parse.urlencode(params)
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            else:
                data = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection(self.host, self.port, timeout=REQ_TIMEOUT)
        try:
            conn.putrequest(method, path)
            for k, v in hdrs.items():
                conn.putheader(k, v)
            if data is not None:
                conn.putheader("Content-Length", str(len(data)))
            conn.endheaders()
            if data is not None:
                try:
                    conn.send(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            resp = conn.getresponse()
            body = resp.read()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            return Response(resp.status, headers, body)
        finally:
            conn.close()

    def get(self, path, params=None):
        return self.request("GET", path, params=params)

    def post(self, path, body=None, headers=None):
        return self.request("POST", path, body=body, headers=headers)

    def create(self, doc):
        r = self.post("/trajectories", doc)
        assert r.status == 201, (r.status, r.raw)
        return r.json


def start_server(address="127.0.0.1", port=None, extra_args=None):
    port = port or free_port()
    args = [sys.executable, ENTRY]
    if extra_args is None:
        args += ["--port", str(port), "--address", address]
    else:
        args += extra_args
    proc = subprocess.Popen(
        args,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        text=True,
    )
    result = {}

    def reader():
        try:
            result["line"] = proc.stdout.readline()
        except Exception as e:  # pragma: no cover
            result["err"] = e

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(START_TIMEOUT)
    line = result.get("line")
    if not line:
        stop_server(proc)
        pytest.fail("server did not print READY line in time")
    # Wait until it accepts connections.
    deadline = time.time() + START_TIMEOUT
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                break
        except OSError:
            time.sleep(0.05)
    return Server(proc, "127.0.0.1", port, line.rstrip("\r\n"))


def stop_server(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    if proc.stdout:
        try:
            proc.stdout.close()
        except Exception:
            pass


@pytest.fixture
def server():
    srv = start_server()
    try:
        yield srv
    finally:
        stop_server(srv.proc)


def null_step(role, content):
    return {"role": role, "content": content, "input_tokens": None,
            "output_tokens": None, "cost": None}


def asst(content, inp, out, cost):
    return {"role": "assistant", "content": content, "input_tokens": inp,
            "output_tokens": out, "cost": cost}


BASE_DOC = {
    "date": "2025-10-12T00:00:00Z",
    "task": "cot_math_gsm8k",
    "environment": "local-sim",
    "model": "gpt-x-pro",
    "framework": "my-agent-v2",
    "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
    "trajectory": [
        null_step("system", "You are helpful."),
        null_step("user", "What is 2+2?"),
        asst("Thinking... Answer: 4", 12, 20, 0.0025),
        null_step("environment", "graded: correct"),
        asst("Final answer: 4", 3, 28, 0.0039),
    ],
}


def make_doc(**overrides):
    d = copy.deepcopy(BASE_DOC)
    d.update(copy.deepcopy(overrides))
    return d
