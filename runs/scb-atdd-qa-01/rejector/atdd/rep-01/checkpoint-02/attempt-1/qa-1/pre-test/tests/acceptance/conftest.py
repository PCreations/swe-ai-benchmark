"""Shared fixtures for rejector acceptance tests.

Provides an in-process mock OpenAI-compatible chat completions server and a
helper to run ``python rejector.py run ...`` as a subprocess.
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
REJECTOR = REPO_ROOT / "rejector.py"
RUN_TIMEOUT = 50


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
    """Mock chat completions server.

    ``handler(body, call_index)`` returns a ``Reply``. ``call_index`` is the
    0-based number of previous requests carrying the same user prompt, which
    keeps responses deterministic under concurrency (each row's attempts are
    sequential, but rows are interleaved).
    """

    def __init__(self):
        self.handler = lambda body, idx: Reply("ok")
        self.requests = []
        self.lock = threading.Lock()
        self.per_prompt = {}
        self.inflight = 0
        self.max_inflight = 0
        server = self

        class H(BaseHTTPRequestHandler):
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
                with server.lock:
                    server.requests.append({"path": self.path, "body": body})
                    server.inflight += 1
                    server.max_inflight = max(server.max_inflight, server.inflight)
                    key = _user_prompt(body)
                    idx = server.per_prompt.get(key, 0)
                    server.per_prompt[key] = idx + 1
                try:
                    if self.path.rstrip("/") != "/v1/chat/completions":
                        reply = Reply(status=404)
                    else:
                        reply = server.handler(body, idx)
                    if reply.delay:
                        time.sleep(reply.delay)
                    if reply.status >= 400:
                        payload = json.dumps({"error": {"message": "mock error"}}).encode()
                    else:
                        payload = json.dumps({
                            "id": "chatcmpl-mock",
                            "object": "chat.completion",
                            "model": (body or {}).get("model"),
                            "choices": [{
                                "index": 0,
                                "message": {"role": "assistant", "content": reply.content},
                                "finish_reason": reply.finish_reason,
                            }],
                            "usage": {
                                "prompt_tokens": reply.prompt_tokens,
                                "completion_tokens": reply.completion_tokens,
                                "total_tokens": reply.prompt_tokens + reply.completion_tokens,
                            },
                        }).encode()
                    self.send_response(reply.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                finally:
                    with server.lock:
                        server.inflight -= 1

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _user_prompt(body):
    try:
        for m in body["messages"]:
            if m.get("role") == "user":
                return m.get("content")
    except Exception:
        pass
    return None


def user_prompt(body):
    return _user_prompt(body)


def system_prompt(body):
    for m in body["messages"]:
        if m.get("role") == "system":
            return m.get("content")
    return None


@pytest.fixture
def server():
    s = MockServer()
    yield s
    s.close()


def make_config(api_url, *, scheme="greedy", temperature=None, max_tokens=64,
                n=None, evaluation=None, system="Solve it.", user="{question}",
                model="mock-model", rpm=600, output_field="solution", name="t"):
    """Build YAML config text. ``evaluation`` is a dict of str->str or None."""
    lines = [
        "task:",
        '  name: "%s"' % name,
        '  api_url: "%s"' % api_url,
        '  model: "%s"' % model,
        "  rpm: %d" % rpm,
        "  prompt:",
        "    system: %s" % json.dumps(system),
        "    user: %s" % json.dumps(user),
        "  generation:",
        '    scheme: "%s"' % scheme,
    ]
    if temperature is not None:
        lines.append("    temperature: %s" % temperature)
    if max_tokens is not None:
        lines.append("    max_tokens: %d" % max_tokens)
    if n is not None:
        lines.append("    n: %d" % n)
    if evaluation is not None:
        lines.append("  evaluation:")
        for k, v in evaluation.items():
            # single-quoted YAML scalars keep backslashes literal
            lines.append("    %s: '%s'" % (k, str(v).replace("'", "''")))
    lines.append('  output_field: "%s"' % output_field)
    return "\n".join(lines) + "\n"


class Result:
    def __init__(self, proc, output_path):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.output_path = output_path

    @property
    def rows(self):
        text = Path(self.output_path).read_text()
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    @property
    def summary(self):
        return json.loads(self.stdout.strip())


@pytest.fixture
def run(tmp_path):
    def _run(config_text, rows, extra_args=(), raw_input=None):
        cfg = tmp_path / "task.yaml"
        cfg.write_text(config_text)
        inp = tmp_path / "input.jsonl"
        if raw_input is not None:
            inp.write_text(raw_input)
        else:
            inp.write_text("".join(json.dumps(r) + "\n" for r in rows))
        out = tmp_path / "out.jsonl"
        cmd = [sys.executable, str(REJECTOR), "run", "--config", str(cfg),
               "--input", str(inp), "--output", str(out), *extra_args]
        env = dict(os.environ)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
                  "https_proxy", "all_proxy"):
            env.pop(k, None)
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=RUN_TIMEOUT, cwd=str(REPO_ROOT),
                              stdin=subprocess.DEVNULL, env=env)
        return Result(proc, out)
    return _run
