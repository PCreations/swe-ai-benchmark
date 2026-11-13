"""Mock OpenAI-compatible server: serial processing queue at a fixed rpm."""
import json, random, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RPM = float(sys.argv[2]) if len(sys.argv) > 2 else 60
lock = threading.Lock()
next_free = [0.0]
count = {"n": 0}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with lock:
            count["n"] += 1
            k = count["n"]
            now = time.monotonic()
            start = max(now, next_free[0]); next_free[0] = start + 60.0 / RPM
            done = next_free[0]
        time.sleep(max(0, done - time.monotonic()))
        user = body["messages"][-1]["content"]
        if "FAIL5XX" in user:
            self.send_response(503); self.end_headers(); self.wfile.write(b"{}"); return
        if "FLAKY" in user and k % 2 == 1:
            self.send_response(500); self.end_headers(); return
        ans = random.choice(["5", "7"]) if body["temperature"] > 0 else "5"
        resp = {"id": "x", "choices": [{"index": 0, "message": {"role": "assistant", "content": "2 + 3 = %s\n#### %s" % (ans, ans)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        data = json.dumps(resp).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
