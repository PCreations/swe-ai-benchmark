import os, sys, random, shutil, subprocess, json
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "xt"))
from xtest_lib import pyrun, build_cpp, cpprun, canon, PY, GEN
W = os.path.join(ROOT, "xt", "xb3")
def fam(rnd):
    kind = rnd.choice(["plain2", "hyst2", "plain3", "hyst3", "hystmid"])
    def f(vals):
        out = []; s = "low"
        for v in vals:
            if kind == "plain2": s = "high" if v >= 60 else "low"
            elif kind == "hyst2":
                if s == "low" and v >= 70: s = "high"
                elif s == "high" and v < 30: s = "low"
            elif kind == "plain3": s = "high" if v >= 70 else ("medium" if v >= 40 else "low")
            elif kind == "hyst3":
                if v >= 80: s = "high"
                elif v < 20: s = "low"
                elif s == "low" and v >= 50: s = "medium"
                elif s == "high" and v < 50: s = "medium"
            else:
                if s == "low" and v > 60: s = "mid"
                elif s == "mid" and v > 85: s = "high"
                elif s == "mid" and v < 25: s = "low"
                elif s == "high" and v < 50: s = "mid"
            out.append(s)
        return out
    return kind, f
def write(p, ids, vals, bands=None, fmt="csv"):
    with open(p, "w") as fh:
        if fmt in ("csv", "tsv"):
            sp = "," if fmt == "csv" else "\t"
            fh.write(sp.join(["id","value"] + (["band"] if bands else [])) + "\n")
            for k, (i, v) in enumerate(zip(ids, vals)):
                fh.write(sp.join([str(i), str(v)] + ([bands[k]] if bands else [])) + "\n")
        elif fmt == "json":
            rs = []
            for k, (i, v) in enumerate(zip(ids, vals)):
                r = {"id": i, "value": v}
                if bands: r["band"] = bands[k]
                rs.append(r)
            json.dump(rs, fh, indent=1)
        else:
            for k, (i, v) in enumerate(zip(ids, vals)):
                r = {"id": i, "value": v}
                if bands: r["band"] = bands[k]
                fh.write(json.dumps(r) + "\n")
for seed in range(int(sys.argv[1]), int(sys.argv[2])):
    rnd = random.Random(seed)
    kind, f = fam(rnd)
    fmt = rnd.choice(["csv", "jsonl", "tsv", "json"])
    n = rnd.randint(10, 30)
    vals = [15, 45, 90] + [(rnd.randint(0, 100) if rnd.random()<0.7 else round(rnd.uniform(0,100),1)) for _ in range(n - 3)]
    d = os.path.join(W, str(seed)); shutil.rmtree(d, ignore_errors=True); os.makedirs(d + "/s")
    write(d + "/s/input." + fmt, range(101, 101 + n), vals, None, fmt)
    write(d + "/s/output." + fmt, range(101, 101 + n), vals, f(vals), fmt)
    big = [(rnd.randint(0, 100) if rnd.random()<0.7 else round(rnd.uniform(0,100),1)) for _ in range(500)]
    bp = d + "/big." + fmt
    write(bp, range(1, 501), big, None, fmt)
    for lang in ("python", "cpp"):
        subprocess.check_call([PY, GEN, "m", "--output", os.path.join(d, lang), "--sample", d + "/s", "--" + lang])
    exe = build_cpp(os.path.join(d, "cpp"))
    res = []
    for path in (d + "/s/input." + fmt, bp):
        p = canon(pyrun(os.path.join(d, "python"), path))
        res.append(p == canon(cpprun(exe, "-", path)))
        res.append(p == canon(cpprun(exe, "-", path, -1, 1)))
    print(seed, kind, fmt, res, flush=True)
