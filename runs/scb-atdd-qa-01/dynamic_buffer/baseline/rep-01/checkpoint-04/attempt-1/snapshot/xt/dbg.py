import sys, json, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dynamic_buffer as db
orig_verify = db.verify
def v(t, st, ys):
    r = orig_verify(t, st, ys)
    if t.get("t") == "fsm": print("CAND", r, json.dumps({k: t[k] for k in ("mode", "rules", "p", "init")}))
    return r
db.verify = v
d = sys.argv[1]
sp = db.infer_spec(d + "/input.csv", d + "/output.csv", "csv")
