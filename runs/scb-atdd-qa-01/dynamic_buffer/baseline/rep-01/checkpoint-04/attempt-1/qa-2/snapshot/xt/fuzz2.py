import os, sys, random, shutil, subprocess, json, importlib
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
W = os.path.join(ROOT, "xt", "fz2")
import dynamic_buffer as db

def fam(name, a, b):
    def f(vals):
        out = []; s = "low"
        for v in vals:
            if name == "plain2":
                s = "high" if v >= a else "low"
            elif name == "hyst2":
                if s == "low" and v >= a: s = "high"
                elif s == "high" and v <= b: s = "low"
            elif name == "hyst2s":
                if s == "low" and v > a: s = "high"
                elif s == "high" and v < b: s = "low"
            elif name == "plain3":
                s = "high" if v >= a else ("mid" if v >= b else "low")
            out.append(s)
        return out
    return f

def write(p, ids, vals, bands=None):
    with open(p, "w") as f:
        f.write("id,value" + (",band" if bands else "") + "\n")
        for k, (i, v) in enumerate(zip(ids, vals)):
            f.write("%d,%d%s\n" % (i, v, ("," + bands[k]) if bands else ""))

def run(seed):
    rnd = random.Random(seed)
    name = rnd.choice(["plain2", "hyst2", "hyst2s", "plain3"])
    if name == "plain3":
        a = rnd.choice([70, 75, 80]); b = rnd.choice([30, 40, 50]) if False else rnd.choice([46, 50, 60])
    elif name == "plain2":
        a = rnd.choice([50, 60, 70, 80]); b = 0
    else:
        a = rnd.choice([70, 75, 80]); b = rnd.choice([20, 25, 30, 40])
    n = rnd.randint(20, 80)
    vals = [15, 45, 90] + [rnd.randint(0, 100) for _ in range(n - 3)]
    f = fam(name, a, b)
    d = os.path.join(W, str(seed)); shutil.rmtree(d, ignore_errors=True); os.makedirs(d + "/s")
    write(d + "/s/input.csv", range(101, 101 + n), vals)
    write(d + "/s/output.csv", range(101, 101 + n), vals, f(vals))
    big = [rnd.randint(0, 100) for _ in range(300)]
    write(d + "/big.csv", range(1, 301), big)
    subprocess.check_call([sys.executable, os.path.join(ROOT, "dynamic_buffer.py"), "m%d" % seed, "--output", d, "--sample", d + "/s", "--python"])
    sys.path.insert(0, d)
    mod = importlib.import_module("m%d" % seed)
    got = [r.get("band") for r in mod.DynamicPreprocessor(8)(d + "/s/input.csv")]
    ok1 = got == f(vals)
    gotb = [r.get("band") for r in mod.DynamicPreprocessor(8)(d + "/big.csv")]
    tb = f(big)
    nb = sum(x != y for x, y in zip(gotb, tb)) + abs(len(gotb) - len(tb))
    print(seed, name, a, b, n, "sample", "OK" if ok1 else "FAIL", "big_err", nb, flush=True)
    if not ok1: print("   ", vals, "\n    exp", f(vals), "\n    got", got)

for s in range(int(sys.argv[1]), int(sys.argv[2])):
    try: run(s)
    except Exception as e: print(s, "EXC", e)
