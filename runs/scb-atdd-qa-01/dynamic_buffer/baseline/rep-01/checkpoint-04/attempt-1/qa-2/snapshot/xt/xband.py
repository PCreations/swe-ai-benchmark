import os, sys, random, shutil, subprocess, json
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "xt"))
from fuzz_lib import fam, write
from xtest_lib import pyrun, build_cpp, cpprun, canon
W = os.path.join(ROOT, "xt", "xb")
def run(seed):
    rnd = random.Random(seed)
    name = rnd.choice(["plain2", "hyst2", "hyst2s", "plain3"])
    if name == "plain3":
        a = rnd.choice([70, 75, 80]); b = rnd.choice([46, 50, 60])
    elif name == "plain2":
        a = rnd.choice([50, 60, 70, 80]); b = 0
    else:
        a = rnd.choice([70, 75, 80]); b = rnd.choice([20, 25, 30, 40])
    n = rnd.randint(8, 20)
    vals = [15, 45, 90] + [rnd.randint(0, 100) for _ in range(n - 3)]
    f = fam(name, a, b)
    d = os.path.join(W, str(seed)); shutil.rmtree(d, ignore_errors=True); os.makedirs(d + "/s")
    write(d + "/s/input.csv", range(101, 101 + n), vals)
    write(d + "/s/output.csv", range(101, 101 + n), vals, f(vals))
    for lang in ("python", "cpp"):
        subprocess.check_call([sys.executable, os.path.join(ROOT, "dynamic_buffer.py"), "m", "--output", os.path.join(d, lang), "--sample", d + "/s", "--" + lang])
    p = canon(pyrun(os.path.join(d, "python"), d + "/s/input.csv"))
    exe = build_cpp(os.path.join(d, "cpp"))
    c = canon(cpprun(exe, "-", d + "/s/input.csv"))
    print(seed, name, a, b, "OK" if p == c else "DIFF", flush=True)
    if p != c:
        for x, y in zip(p, c):
            if x != y: print("  py", x, "\n  cpp", y)
for s in range(int(sys.argv[1]), int(sys.argv[2])):
    run(s)
