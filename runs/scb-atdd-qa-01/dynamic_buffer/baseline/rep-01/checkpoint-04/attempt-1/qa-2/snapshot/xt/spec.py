import sys, json, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dynamic_buffer as db
d = sys.argv[1]
sp = db.infer_spec(d + "/input.csv", d + "/output.csv", "csv")
for c, t in zip(sp["columns"], sp["transforms"]):
    print(c, json.dumps(t))
print("filter", json.dumps(sp["filter"]))
