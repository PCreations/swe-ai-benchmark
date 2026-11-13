import io, json, sys, os, time, threading, urllib.request
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
import rejector
LOG=[]
class Resp(io.BytesIO):
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): pass
def fake(req, timeout=None):
    b = json.loads(req.data); time.sleep(0.05)
    sysm = b["messages"][0]["content"]; user = b["messages"][-1]["content"]
    LOG.append((b["model"], user[:30]))
    if "quality evaluator" in sysm:
        out = "8" if "GOOD" in user else "3/10"
    elif "multiple choice" in sysm:
        out = "The answer is B) Paris"
    elif "Python function" in sysm:
        out = "good code"
    elif "math" in sysm:
        out = "so #### 4"
    else:
        out = "GOOD essay" if "nice" in user else "bad"
    return Resp(json.dumps({"choices":[{"message":{"content":out},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}).encode())
urllib.request.urlopen = fake
r = rejector.main(sys.argv[1:])
sys.stderr.write("LOG models: %s\n" % sorted(set(m for m,_ in LOG)))
sys.exit(r)
