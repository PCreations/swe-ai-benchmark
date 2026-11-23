"""QA round 2: '[checkpoint 2, regression] first number extract' failed with
``assert '7.5' == '8'``: an earlier row consumed a response intended for a
later row (or vice versa).

QA's mock server hands out canned responses in the order requests arrive
(response k answers the k-th request). The spec requires: "rows are still
paired with outputs in input order even when requests overlap; concurrent
execution must not cause a later input row to consume the response intended
for an earlier row". So with default settings (no explicit concurrency), the
k-th request that reaches the server must belong to input row k, for a
single-attempt greedy run.
"""

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import REJECTOR, REPO_ROOT, RUN_TIMEOUT


class QueueServer:
    """Answers the k-th request with ``replies[k]`` regardless of content."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.lock = threading.Lock()
        self.count = 0
        self.seen = []
        server = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                with server.lock:
                    k = server.count
                    server.count += 1
                    server.seen.append(body)
                content = server.replies[k] if k < len(server.replies) else "0"
                time.sleep(0.02)  # widen the overlap window between requests
                payload = json.dumps({
                    "id": "x", "object": "chat.completion", "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": content}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                              "total_tokens": 15},
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _run(tmp_path, url, rows, rpm=600):
    cfg = tmp_path / "task.yaml"
    cfg.write_text(f"""
task:
  name: "fn"
  api_url: "{url}"
  model: "m"
  rpm: {rpm}
  prompt:
    system: "Solve."
    user: "{{question}}"
  generation:
    scheme: "greedy"
    max_tokens: 32
  evaluation:
    type: "exact_match"
    answer_field: "answer"
    extract: "first_number"
  output_field: "solution"
""")
    inp = tmp_path / "in.jsonl"
    inp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "out.jsonl"
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
              "https_proxy", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    proc = subprocess.run(
        [sys.executable, str(REJECTOR), "run", "--config", str(cfg),
         "--input", str(inp), "--output", str(out)],
        capture_output=True, text=True, timeout=RUN_TIMEOUT, cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL, env=env)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(l) for l in out.read_text().splitlines() if l.strip()], proc


def _first_user(body):
    for m in body.get("messages") or []:
        if m.get("role") == "user":
            return m.get("content")
    return None


N = 40


@pytest.mark.parametrize("rpm", [600, 6000])
def test_first_number_rows_paired_with_responses_in_arrival_order(tmp_path, rpm):
    # Row i expects answer str(i+1)+"" ; response i says "<i+1> then 7.5".
    rows = [{"question": f"q{i}", "answer": str(i + 1)} for i in range(N)]
    replies = [f"{i + 1} out of 10, then 7.5" for i in range(N)]
    srv = QueueServer(replies)
    try:
        out, _ = _run(tmp_path, srv.url, rows, rpm=rpm)
        arrival = [_first_user(b) for b in srv.seen]
    finally:
        srv.close()
    assert arrival == [f"q{i}" for i in range(N)]
    assert [o["result"]["extracted_answer"] for o in out] == [str(i + 1) for i in range(N)]
    assert all(o["result"]["passed"] for o in out)


def test_first_number_small_qa_like_scenario(tmp_path):
    rows = [{"question": "q1", "answer": "8"}, {"question": "q2", "answer": "7.5"},
            {"question": "q3", "answer": "2"}]
    replies = ["8 out of 10, maybe 9", "Score: 7.5 then 7", "first 1 then 2"]
    for attempt in range(15):
        d = tmp_path / str(attempt)
        d.mkdir()
        srv = QueueServer(replies)
        try:
            out, _ = _run(d, srv.url, rows)
        finally:
            srv.close()
        assert [o["result"]["extracted_answer"] for o in out] == ["8", "7.5", "1"]
        assert [o["result"]["passed"] for o in out] == [True, True, False]
