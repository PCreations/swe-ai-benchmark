import io, json, sys, os, time, threading, urllib.request
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
import rejector
lock = threading.Lock(); st = {"inflight": 0, "max": 0, "n": 0}
DELAY = float(os.environ.get("FAKE_DELAY", "0.05"))
PT = int(os.environ.get("FAKE_PT", "100")); CT = int(os.environ.get("FAKE_CT", "50"))
class Resp(io.BytesIO):
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): pass
def fake(req, timeout=None):
    b = json.loads(req.data)
    with lock:
        st["inflight"] += 1; st["n"] += 1; st["max"] = max(st["max"], st["inflight"])
    user = b["messages"][-1]["content"]
    # variable delays to shuffle completion order
    time.sleep(DELAY * (1 + (hash(user) % 3)))
    if user.startswith("JSON:"):
        out = user[5:]
    else:
        out = "echo " + user
    with lock: st["inflight"] -= 1
    return Resp(json.dumps({"choices":[{"message":{"content":out},"finish_reason":"stop"}],"usage":{"prompt_tokens":PT,"completion_tokens":CT,"total_tokens":PT+CT}}).encode())
urllib.request.urlopen = fake
r = rejector.main(sys.argv[1:])
sys.stderr.write("FAKE max_inflight=%d calls=%d\n" % (st["max"], st["n"]))
sys.exit(r)
