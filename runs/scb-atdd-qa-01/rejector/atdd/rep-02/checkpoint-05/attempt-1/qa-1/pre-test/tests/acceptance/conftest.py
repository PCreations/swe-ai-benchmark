"""Shared fixtures for rejector acceptance tests.

Provides an in-process mock OpenAI-compatible chat completions server and a
helper to run the CLI as a subprocess.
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

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRY = REPO_ROOT / "rejector.py"

PROMPT_TOKENS = 11
COMPLETION_TOKENS = 7


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []  # list of parsed JSON bodies, in arrival order
        self.paths = []
        self.counts = {}  # user content -> number of requests seen
        # user content -> list of responses; each entry is a str (content)
        # or an int (HTTP status to return). Last entry repeats.
        self.script = {}
        # user content -> delay in seconds before responding
        self.delays = {}
        self.default_delay = 0.0
        self.inflight = 0
        self.max_inflight = 0

    def requests_for(self, user_content):
        with self.lock:
            return [r for r in self.requests if _user_content(r) == user_content]


def _user_content(body):
    for m in body.get("messages", []):
        if m.get("role") == "user":
            return m.get("content")
    return None


def _make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # silence
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                body = {}
            user = _user_content(body)
            with state.lock:
                state.requests.append(body)
                state.paths.append(self.path)
                idx = state.counts.get(user, 0)
                state.counts[user] = idx + 1
                state.inflight += 1
                state.max_inflight = max(state.max_inflight, state.inflight)
                script = state.script.get(user)
                delay = state.delays.get(user, state.default_delay)
            try:
                if delay:
                    time.sleep(delay)
                if self.path.rstrip("/") != "/v1/chat/completions":
                    self._send(404, {"error": "not found"})
                    return
                if script:
                    item = script[min(idx, len(script) - 1)]
                else:
                    item = "Echo: %s" % user
                if isinstance(item, int):
                    self._send(item, {"error": {"message": "server error"}})
                    return
                resp = {
                    "id": "chatcmpl-test%d" % idx,
                    "object": "chat.completion",
                    "model": body.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": item},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": PROMPT_TOKENS,
                        "completion_tokens": COMPLETION_TOKENS,
                        "total_tokens": PROMPT_TOKENS + COMPLETION_TOKENS,
                    },
                }
                self._send(200, resp)
            finally:
                with state.lock:
                    state.inflight -= 1

        def _send(self, status, obj):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


@pytest.fixture
def server():
    state = MockState()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    state.url = "http://127.0.0.1:%d" % httpd.server_address[1]
    try:
        yield state
    finally:
        httpd.shutdown()
        httpd.server_close()


def write_config(path, task):
    """Write config as JSON (a valid subset of YAML)."""
    Path(path).write_text(json.dumps({"task": task}, indent=2), encoding="utf-8")


def write_jsonl(path, rows):
    Path(path).write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )


def read_jsonl(path):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [json.loads(l) for l in lines if l.strip()]


class Result:
    def __init__(self, proc, output_path):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.output_path = output_path

    @property
    def summary(self):
        text = self.stdout.strip()
        try:
            return json.loads(text)
        except Exception:
            # take the last JSON object line
            for line in reversed(text.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        return json.loads(line)
                    except Exception:
                        continue
            raise AssertionError("no JSON summary on stdout: %r" % self.stdout)

    @property
    def rows(self):
        return read_jsonl(self.output_path)


def run_cli(tmp_path, task, rows, extra_args=(), timeout=50, config_name="task.yaml"):
    cfg = tmp_path / config_name
    inp = tmp_path / "input.jsonl"
    out = tmp_path / "output.jsonl"
    write_config(cfg, task)
    write_jsonl(inp, rows)
    cmd = [
        sys.executable,
        str(ENTRY),
        "run",
        "--config",
        str(cfg),
        "--input",
        str(inp),
        "--output",
        str(out),
        *[str(a) for a in extra_args],
    ]
    env = dict(os.environ)
    env.pop("HTTP_PROXY", None)
    env.pop("http_proxy", None)
    env.pop("HTTPS_PROXY", None)
    env.pop("https_proxy", None)
    env.pop("ALL_PROXY", None)
    env.pop("all_proxy", None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=env,
    )
    return Result(proc, out)


def base_task(url, **overrides):
    task = {
        "name": "math_solve",
        "api_url": url,
        "model": "gpt-4",
        "rpm": 600,
        "prompt": {
            "system": "Solve the math problem. Final answer after ####.",
            "user": "{question}",
        },
        "generation": {"scheme": "greedy", "max_tokens": 256},
        "evaluation": {
            "type": "exact_match",
            "answer_field": "answer",
            "extract": "last_number",
        },
        "output_field": "solution",
    }
    task.update(overrides)
    return task
