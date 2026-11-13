import io, json, sys, os, time, threading, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import rejector
LOG = os.environ.get("REQLOG")
lock = threading.Lock(); inflight = {"n": 0, "max": 0}
class Resp(io.BytesIO):
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): pass
def fake(req, timeout=None):
    body = json.loads(req.data)
    with lock:
        inflight["n"] += 1; inflight["max"] = max(inflight["max"], inflight["n"])
        if LOG:
            open(LOG, "a").write(json.dumps({"url": req.full_url, "body": body}) + "\n")
    time.sleep(0.3)
    with lock: inflight["n"] -= 1
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    if req.full_url.endswith("/v1/completions"):
        p = body["prompt"]
        n = p.count("<tool_response>")
        if "LOOP" in p or n == 0:
            t = '<tool_call>\n{"name": "lookup", "arguments": {"key": "employees"}}\n</tool_call>'
        else:
            t = "The company has 142 employees."
        return Resp(json.dumps({"choices": [{"text": t, "finish_reason": "stop"}], "usage": usage}).encode())
    msgs = body["messages"]
    ntool = sum(1 for m in msgs if m["role"] == "tool")
    if "LOOP" in msgs[-1].get("content", "") or ("LOOP" in json.dumps(msgs)) or ntool == 0:
        msg = {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{\"key\": \"revenue_q1\"}"}},
            {"id": "c2", "type": "function", "function": {"name": "calculate", "arguments": "{\"expression\": \"1+1\"}"}},
            {"id": "c3", "type": "function", "function": {"name": "py", "arguments": "{\"code\": \"print(6*7)\"}"}}]}
        fr = "tool_calls"
    else:
        msg = {"role": "assistant", "content": "Answer: " + msgs[-3]["content"]}
        fr = "stop"
    return Resp(json.dumps({"choices": [{"message": msg, "finish_reason": fr}], "usage": usage}).encode())
urllib.request.urlopen = fake
rc = rejector.main(sys.argv[1:])
sys.stderr.write("max inflight %d\n" % inflight["max"])
sys.exit(rc)
