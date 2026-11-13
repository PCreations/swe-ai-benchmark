import io, json, sys, os, urllib.request, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import rejector
log = []; lock = threading.Lock(); cnt = {"k": 0}
class Resp(io.BytesIO):
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): pass
def fake(req, timeout=None):
    body = json.loads(req.data)
    with lock:
        cnt["k"] += 1; k = cnt["k"]; log.append(body)
    ans = "42" if k % 3 == 0 else "7"
    return Resp(json.dumps({"choices": [{"message": {"content": "#### " + ans}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode())
urllib.request.urlopen = fake
rc = rejector.main(sys.argv[1:])
with open(os.environ.get("REQLOG", os.devnull), "w") as f: json.dump(log, f)
sys.exit(rc)
