import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRY = os.path.join(ROOT, "trajectory_api.py")
STARTUP_TIMEOUT = 15
REQUEST_TIMEOUT = 15


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def content_type(self):
        return self.headers.get("Content-Type", "")

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class Client:
    def __init__(self, base):
        self.base = base

    def request(self, method, path, body=None, headers=None, raw=None):
        hdrs = dict(headers or {})
        data = None
        if raw is not None:
            data = raw
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
                return Response(r.status, r.headers, r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, e.headers, e.read())

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body=body, **kw)


class Server:
    def __init__(self, address="127.0.0.1", port=None):
        self.address = address
        self.port = port or _free_port()
        self.proc = None
        self.ready_line = None

    def start(self, extra_args=None):
        args = [sys.executable, ENTRY]
        if extra_args is None:
            args += ["--port", str(self.port), "--address", self.address]
        else:
            args += extra_args
        self.proc = subprocess.Popen(
            args,
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
        )
        q = queue.Queue()

        def reader():
            try:
                for line in self.proc.stdout:
                    q.put(line)
            except Exception:
                pass
            q.put(None)

        threading.Thread(target=reader, daemon=True).start()
        deadline = time.time() + STARTUP_TIMEOUT
        while time.time() < deadline:
            try:
                line = q.get(timeout=max(0.05, deadline - time.time()))
            except queue.Empty:
                break
            if line is None:
                break
            if line.startswith("READY"):
                self.ready_line = line.rstrip("\r\n")
                return self
        self.stop()
        raise RuntimeError("server did not print READY line in time")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


@pytest.fixture
def server():
    s = Server().start()
    try:
        yield s
    finally:
        s.stop()


@pytest.fixture
def client(server):
    return Client("http://127.0.0.1:%d" % server.port)


def step(role, content="x", it=None, ot=None, cost=None):
    return {"role": role, "content": content, "input_tokens": it, "output_tokens": ot, "cost": cost}


def make_doc(**overrides):
    doc = {
        "date": "2025-10-12T00:00:00Z",
        "task": "cot_math_gsm8k",
        "environment": "local-sim",
        "model": "gpt-x-pro",
        "framework": "my-agent-v2",
        "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
        "trajectory": [
            step("system", "You are helpful."),
            step("user", "What is 2+2?"),
            step("assistant", "Thinking... Answer: 4", 12, 20, 0.0025),
            step("environment", "graded: correct"),
            step("assistant", "Final answer: 4", 3, 28, 0.0039),
        ],
    }
    doc.update(overrides)
    return doc
