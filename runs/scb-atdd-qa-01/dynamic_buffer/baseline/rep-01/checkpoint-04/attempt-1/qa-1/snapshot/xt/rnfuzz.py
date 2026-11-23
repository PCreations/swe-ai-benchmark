import sys, os, random, json, collections
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import dynamic_buffer as db
W = os.path.join(ROOT, "xt", "rn"); os.makedirs(W, exist_ok=True)
def truth(rows):
    st = {}; o = []
    for r in rows:
        k = (r[0], r[1]); st[k] = st.get(k, 0) + 1; o.append(r + [str(st[k])])
    return o
def wr(p, hdr, rows):
    with open(p, "w") as f:
        f.write(",".join(hdr) + "\n")
        for r in rows: f.write(",".join(r) + "\n")
cnt = collections.Counter()
for seed in range(int(sys.argv[1]), int(sys.argv[2])):
    rnd = random.Random(seed)
    n = rnd.randint(4, 10)
    us = ["u1", "u2", "u3"][:rnd.randint(1, 3)]
    rows = [[rnd.choice(us), rnd.choice("AB"), str(rnd.choice([100,150,200,250,300,50,75]))] for _ in range(n)]
    rows[0][:2] = ["u1", "A"]; rows[1][:2] = ["u1", "B"]
    wr(W + "/input.csv", ["user_id", "category", "value"], rows)
    wr(W + "/output.csv", ["user_id", "category", "value", "row_num"], truth(rows))
    try:
        spec = db.infer_spec(W + "/input.csv", W + "/output.csv", "csv")
    except Exception as e:
        print(seed, "EXC", e, rows); continue
    t = spec["transforms"][-1]
    desc = json.dumps({k: t.get(k) for k in ("t", "fn", "part", "seg", "L", "R", "src", "desc")}, sort_keys=True)
    good = t.get("fn") == "count" and sorted(t.get("part") or []) == ["category", "user_id"] and not t.get("seg") and t.get("L") is None
    cnt[good] += 1
    if not good and len({r[0] for r in rows}) > 1: print(seed, json.dumps(t), rows)
print(cnt)
