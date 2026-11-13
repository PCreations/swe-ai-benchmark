"""In-process test: patches urlopen with a simulated queued server."""
import io, json, random, sys, threading, time, urllib.error, urllib.request, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rejector

RPM = float(os.environ.get("MOCK_RPM", "120"))
lock = threading.Lock(); state = {"free": 0.0, "k": 0}

class Resp(io.BytesIO):
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): pass

def fake_urlopen(req, timeout=None):
    body = json.loads(req.data)
    with lock:
        state["k"] += 1; k = state["k"]
        start = max(time.monotonic(), state["free"]); state["free"] = start + 60.0 / RPM
        done = state["free"]
    time.sleep(max(0, done - time.monotonic()) + 0.3)
    user = body["messages"][-1]["content"]
    if "FAIL5XX" in user or ("FLAKY" in user and k % 2 == 1):
        raise urllib.error.HTTPError(req.full_url, 503, "err", {}, io.BytesIO(b"{}"))
    ans = random.choice(["5", "7"]) if body["temperature"] > 0 else "5"
    return Resp(json.dumps({"id": "x", "choices": [{"index": 0, "message": {"role": "assistant", "content": "2 + 3 = %s\n#### %s" % (ans, ans)}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode())

urllib.request.urlopen = fake_urlopen
sys.exit(rejector.main(sys.argv[1:]))
