import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REJECTOR = ROOT / "rejector.py"
TIMEOUT = 50


class MockServer:
    """OpenAI-compatible mock. `responder(body, server)` returns
    (status, content_or_payload, extra) where extra may hold usage/finish."""

    def __init__(self, responder, delay=0.0):
        self.responder = responder
        self.delay = delay
        self.lock = threading.Lock()
        self.requests = []
        self.paths = []
        self.counters = {}
        self.in_flight = 0
        self.max_in_flight = 0
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw)
                except Exception:
                    body = None
                with srv.lock:
                    srv.requests.append(body)
                    srv.paths.append(self.path)
                    srv.in_flight += 1
                    srv.max_in_flight = max(srv.max_in_flight, srv.in_flight)
                try:
                    if srv.delay:
                        time.sleep(srv.delay)
                    status, content, extra = srv.responder(body, srv)
                finally:
                    with srv.lock:
                        srv.in_flight -= 1
                if status >= 400:
                    data = json.dumps({"error": {"message": "boom"}}).encode()
                else:
                    extra = extra or {}
                    data = json.dumps(
                        {
                            "id": "chatcmpl-test",
                            "object": "chat.completion",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": content},
                                    "finish_reason": extra.get("finish_reason", "stop"),
                                }
                            ],
                            "usage": {
                                "prompt_tokens": extra.get("prompt_tokens", 10),
                                "completion_tokens": extra.get("completion_tokens", 5),
                                "total_tokens": extra.get("prompt_tokens", 10)
                                + extra.get("completion_tokens", 5),
                            },
                        }
                    ).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def bump(self, key):
        with self.lock:
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]

    def user_contents(self):
        out = []
        for b in self.requests:
            for m in b["messages"]:
                if m["role"] == "user":
                    out.append(m["content"])
        return out

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def user_msg(body):
    for m in body["messages"]:
        if m["role"] == "user":
            return m["content"]
    return ""


@pytest.fixture
def make_server():
    servers = []

    def _make(responder, delay=0.0):
        s = MockServer(responder, delay)
        servers.append(s)
        return s

    yield _make
    for s in servers:
        s.close()


def write_config(path, task):
    import yaml

    Path(path).write_text(yaml.safe_dump({"task": task}, sort_keys=False))


def base_task(url, **over):
    task = {
        "name": "t",
        "api_url": url,
        "model": "gpt-4",
        "rpm": 600,
        "prompt": {"system": "Solve. Answer after ####.", "user": "{question}"},
        "generation": {"scheme": "greedy", "temperature": 0.0, "max_tokens": 64, "n": 1},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
        "output_field": "solution",
    }
    task.update(over)
    return task


def write_jsonl(path, rows):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))


def read_jsonl(path):
    return [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]


def parse_summary(stdout):
    s = stdout.strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    for line in reversed(s.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:
                continue
    raise AssertionError("no JSON summary in stdout: %r" % stdout)


def run_tool(tmp_path, task, rows, extra_args=(), raw_input=None):
    cfg = tmp_path / "task.yaml"
    inp = tmp_path / "data.jsonl"
    out = tmp_path / "results.jsonl"
    if task is not None:
        write_config(cfg, task)
    if raw_input is not None:
        inp.write_text(raw_input)
    else:
        write_jsonl(inp, rows)
    cmd = [
        sys.executable,
        str(REJECTOR),
        "run",
        "--config",
        str(cfg),
        "--input",
        str(inp),
        "--output",
        str(out),
        *extra_args,
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path)
    )
    return proc, out
