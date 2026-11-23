import glob, os, sys, subprocess, json, importlib, shutil
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import dynamic_buffer as db
W = os.path.join(ROOT, "xt", "tw")
shutil.rmtree(W, ignore_errors=True)
for k, d in enumerate(sorted(glob.glob(os.path.join(ROOT, "t*", "w_*")))):
    tr = glob.glob(d + "/truth.*")
    big = glob.glob(d + "/big.*")
    if not tr or not big: continue
    fmt = tr[0].rsplit(".", 1)[1]
    name = "mm%d" % k
    subprocess.check_call([sys.executable, os.path.join(ROOT, "dynamic_buffer.py"), name, "--output", W, "--sample", d + "/sample", "--python"])
    sys.path.insert(0, W)
    mod = importlib.import_module(name)
    got = list(mod.DynamicPreprocessor(7)(big[0]))
    truth = list(db._read_rows(tr[0], fmt))
    def nz(v):
        if isinstance(v, bool) or v is None: return str(v).lower()
        try: return "%.6g" % float(v)
        except Exception: return str(v)
    cn = lambda rows: [json.dumps({k: nz(v) for k, v in r.items()}, sort_keys=True) for r in rows]
    a, b = cn(got), cn(truth)
    ok = a == b
    if not ok:
        print("  n", len(a), len(b), sum(x != y for x, y in zip(a, b)))
        for x, y in zip(a, b):
            if x != y: print("  got", x, "\n  exp", y); break
    print(os.path.relpath(d, ROOT), "OK" if ok else "FAIL", flush=True)
