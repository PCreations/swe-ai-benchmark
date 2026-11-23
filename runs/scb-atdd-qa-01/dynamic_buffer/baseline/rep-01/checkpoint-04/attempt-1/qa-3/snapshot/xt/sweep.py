import os, sys, json, random, itertools
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dynamic_buffer as db
rt = None
W = os.environ["TMPDIR"] + "/sw"
VALS = [15,45,90,30,60,10,75,50,85,20,55,95,5,40,70]
rnd = random.Random(1)
BIG = [rnd.randint(0,100) for _ in range(400)]
def lab(vals, a, ge, b, le, mode):
    s = "low"; out = []
    for v in vals:
        up = v >= a if ge else v > a
        dn = v <= b if le else v < b
        if mode == "plain":
            s = "high" if up else "low"
        else:
            if s == "low" and up: s = "high"
            elif s == "high" and dn: s = "low"
        out.append(s)
    return out
def write(p, vals, bands=None):
    with open(p, "w") as f:
        f.write("id,value" + (",band" if bands else "") + "\n")
        for k, v in enumerate(vals):
            f.write("%d,%s%s\n" % (101 + k, v, ("," + bands[k]) if bands else ""))
vals = VALS if len(sys.argv) < 2 else json.loads(sys.argv[1])
seen = set()
for mode in ("hyst", "plain"):
  for a in (50, 60, 70, 75, 80, 85):
    for b in (20, 25, 30, 35, 40, 50):
      for ge in (True, False):
        for le in (True, False):
          if mode == "plain" and (b != 20 or le): continue
          if b >= a: continue
          ys = lab(vals, a, ge, b, le, mode)
          if tuple(ys) in seen: continue
          seen.add(tuple(ys))
          if ys[:4] != ["low","low","high","low"]: continue
          write(W + "/input.csv", vals); write(W + "/output.csv", vals, ys)
          try:
            sp = db.infer_spec(W + "/input.csv", W + "/output.csv", "csv")
          except SystemExit as e:
            print(mode, a, ge, b, le, "ERR", e); continue
          R = db.RT; R["_configure"](sp)
          t = sp["transforms"][2]
          st = R["_cinit"](t); got = []
          for v in BIG:
            got.append(R["_cstep"](t, st, {"id": "1", "value": str(v)}, None))
          exp = lab(BIG, a, ge, b, le, mode)
          err = sum(x != y for x, y in zip(got, exp))
          print(mode, a, ">=" if ge else ">", b, "<=" if le else "<", "err", err, "" if not err else json.dumps(t.get("rules") or t.get("p")), flush=True)
