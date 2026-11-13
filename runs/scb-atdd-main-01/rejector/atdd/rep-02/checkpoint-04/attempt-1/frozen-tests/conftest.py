"""Shared fixtures for rejector acceptance tests.

A mock OpenAI-compatible chat completions server runs in a background thread
on 127.0.0.1 (ephemeral port). Tests configure a ``responder`` callable that
decides the response for each request deterministically from the request body
and the per-prompt call counter.
"""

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
SUBPROCESS_TIMEOUT = 50


class Reply:
    def __init__(self, content="", status=200, prompt_tokens=10,
                 completion_tokens=5, finish_reason="stop", delay=0.0):
        self.content = content
        self.status = status
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.finish_reason = finish_reason
        self.delay = delay


class MockServer:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []  # parsed JSON bodies, in arrival order
        self.paths = []
        self.per_prompt = {}  # user prompt -> count of requests seen
        self.in_flight = 0
        self.max_in_flight = 0
        self.responder = lambda body, idx: Reply("ok")
        self.httpd = None
        self.thread = None

    @property
    def url(self):
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = {}
                user = ""
                for m in body.get("messages", []) or []:
                    if m.get("role") == "user":
                        user = m.get("content", "")
                with server.lock:
                    server.requests.append(body)
                    server.paths.append(self.path)
                    idx = server.per_prompt.get(user, 0)
                    server.per_prompt[user] = idx + 1
                    server.in_flight += 1
                    server.max_in_flight = max(server.max_in_flight,
                                               server.in_flight)
                try:
                    reply = server.responder(body, idx)
                    if reply.delay:
                        time.sleep(reply.delay)
                    if reply.status >= 400:
                        payload = json.dumps({"error": {"message": "boom"}})
                    else:
                        payload = json.dumps({
                            "id": f"chatcmpl-{len(server.requests)}",
                            "object": "chat.completion",
                            "model": body.get("model"),
                            "choices": [{
                                "index": 0,
                                "message": {"role": "assistant",
                                            "content": reply.content},
                                "finish_reason": reply.finish_reason,
                            }],
                            "usage": {
                                "prompt_tokens": reply.prompt_tokens,
                                "completion_tokens": reply.completion_tokens,
                                "total_tokens": reply.prompt_tokens
                                + reply.completion_tokens,
                            },
                        })
                    data = payload.encode("utf-8")
                    self.send_response(reply.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    with server.lock:
                        server.in_flight -= 1

        class Srv(ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 128

        self.httpd = Srv(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()


@pytest.fixture
def server():
    s = MockServer()
    s.start()
    try:
        yield s
    finally:
        s.stop()


def user_content(body):
    for m in body.get("messages", []):
        if m.get("role") == "user":
            return m.get("content")
    return None


def system_content(body):
    for m in body.get("messages", []):
        if m.get("role") == "system":
            return m.get("content")
    return None


def clean_env():
    env = dict(os.environ)
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            del env[k]
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return env


class Runner:
    def __init__(self, tmp_path):
        self.tmp = tmp_path

    def write_config(self, cfg, name="task.yaml"):
        # JSON is a subset of YAML; avoids a test-side yaml dependency.
        p = self.tmp / name
        p.write_text(json.dumps(cfg, indent=2))
        return p

    def write_raw(self, text, name):
        p = self.tmp / name
        p.write_text(text)
        return p

    def write_rows(self, rows, name="input.jsonl"):
        p = self.tmp / name
        p.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return p

    def run(self, config, rows=None, input_path=None, extra=()):
        cfg_path = config if isinstance(config, Path) else \
            self.write_config(config)
        if input_path is None:
            input_path = self.write_rows(rows or [])
        out = self.tmp / "out.jsonl"
        cmd = [sys.executable, str(ROOT / "rejector.py"), "run",
               "--config", str(cfg_path), "--input", str(input_path),
               "--output", str(out), *extra]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                              text=True, timeout=SUBPROCESS_TIMEOUT,
                              env=clean_env(), stdin=subprocess.DEVNULL)
        return Result(proc, out)


class Result:
    def __init__(self, proc, out):
        self.proc = proc
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.out_path = out

    @property
    def rows(self):
        lines = self.out_path.read_text().splitlines()
        return [json.loads(l) for l in lines if l.strip()]

    @property
    def summary(self):
        return json.loads(self.stdout.strip())


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)


def make_config(api_url, scheme="greedy", evaluation="default", **gen):
    generation = {"scheme": scheme, "max_tokens": 128}
    if scheme == "greedy":
        generation["temperature"] = 0.0
    else:
        generation["temperature"] = 0.7
    generation.update(gen)
    task = {
        "name": "test_task",
        "api_url": api_url,
        "model": "test-model",
        "rpm": 600,
        "prompt": {
            "system": "Solve the math problem. Put your final answer after ####.",
            "user": "{question}",
        },
        "generation": generation,
    }
    if evaluation == "default":
        evaluation = {"type": "exact_match", "answer_field": "answer",
                      "extract": "last_number"}
    if evaluation is not None:
        task["evaluation"] = evaluation
    task["output_field"] = "solution"
    return {"task": task}
