import json, os, random, shutil, subprocess, sys
ROOT = os.path.dirname(os.path.abspath(__file__))
GEN = os.path.join(ROOT, "..", "dynamic_buffer.py")
PY = sys.executable
sys.path.insert(0, os.path.join(ROOT, ".."))
import dynamic_buffer as db


def write(path, rows, fmt, cols):
    with open(path, "w", encoding="utf-8", newline="") as f:
        if fmt == "jsonl":
            for r in rows:
                f.write(json.dumps(r) + "\n")
        elif fmt == "json":
            json.dump(rows, f, indent=1)
        else:
            d = "," if fmt == "csv" else "\t"
            f.write(d.join(cols) + "\n")
            for r in rows:
                f.write(d.join("true" if r[c] is True else "false" if r[c] is False else str(r[c]) for c in cols) + "\n")


# ---------------- scenarios: (fmt, row generator, transform)
def cum(rows):
    s = 0; out = []
    for r in rows:
        s += r["value"]; out.append(dict(r, cumulative=s))
    return out

def win_mean(rows, W=5):
    out = []
    for i, r in enumerate(rows):
        w = [x["score"] for x in rows[max(0, i - W + 1):i + 1]]
        out.append({"id": r["id"], "score": r["score"], "avg5": round(sum(w) / len(w), 2)})
    return out

def seg(rows):
    out = []; s = 1; prev = None
    for r in rows:
        p = r["level"] >= 1.0
        if prev is not None and p != prev: s += 1
        prev = p
        out.append(dict(r, segment_id=s))
    return out

def dupnext(rows):
    out = []
    for i, r in enumerate(rows):
        if r["status"] == "duplicate": continue
        if i + 1 < len(rows) and rows[i + 1]["status"] == "duplicate": continue
        out.append(r)
    return out

def dedupe_first(rows):
    out = []; n = 0
    for i, r in enumerate(rows):
        if i and rows[i - 1]["v"] == r["v"]: continue
        n += 1
        out.append({"t": r["t"], "v": r["v"], "row_num": n})
    return out

def keep_last(rows):
    return [r for i, r in enumerate(rows) if not (i + 1 < len(rows) and rows[i + 1]["k"] == r["k"])]

def mode(rows):
    out = []; st = "normal"
    for r in rows:
        if r["temp"] > 30: st = "hot"
        elif r["temp"] < 10: st = "cold"
        out.append({"t": r["t"], "temp": r["temp"], "mode": st})
    return out

def toggle(rows):
    out = []; st = 0
    for r in rows:
        if r["marker"] == "X": st = 1 - st
        out.append({"i": r["i"], "phase": st})
    return out

def filt_cum(rows):
    out = []; s = 0
    for r in rows:
        s += r["amount"]
        if r["age"] >= 21:
            out.append({"id": r["id"], "user": r["name"], "amount_x2": r["amount"] * 2, "total": s})
    return out

def win_count(rows, W=4):
    out = []
    for i, r in enumerate(rows):
        w = rows[max(0, i - W + 1):i + 1]
        out.append({"t": r["t"], "status": r["status"], "errs4": sum(1 for x in w if x["status"] == "err")})
    return out

def session(rows):
    out = []; sid = 0
    for i, r in enumerate(rows):
        if r["gap"] > 30: sid += 1
        if i and rows[i - 1]["user"] == r["user"]:
            out.append({"user": r["user"], "gap": r["gap"], "session_id": sid})
    return out

def cnt_kept(rows):
    out = []; c = 0
    for r in rows:
        if r["status"] == "skip": continue
        c += 1
        out.append({"i": r["i"], "status": r["status"], "n": c, "running": None})
    s = 0
    for o, r in zip(out, [r for r in rows if r["status"] != "skip"]):
        s += r["x"]; o["running"] = s
    return out


SC = {
    "cum": ("csv", lambda i, R: {"t": i + 1, "value": R.randint(0, 50)}, cum),
    "winmean": ("jsonl", lambda i, R: {"id": i + 1, "score": R.randint(0, 100)}, win_mean),
    "seg": ("tsv", lambda i, R: {"t": i + 1, "level": round(R.choice([R.uniform(0, 0.9), R.uniform(1.1, 2)]) if R.random() < 0.3 else 0, 1)}, seg),
    "dupnext": ("json", lambda i, R: {"i": i + 1, "status": R.choice(["ok", "ok", "ok", "start", "duplicate"])}, dupnext),
    "dedupe": ("csv", lambda i, R: {"t": i + 1, "v": R.choice(["a", "b", "c"])}, dedupe_first),
    "keeplast": ("jsonl", lambda i, R: {"i": i + 1, "k": R.randint(1, 3), "w": R.randint(0, 9)}, keep_last),
    "mode": ("csv", lambda i, R: {"t": i + 1, "temp": R.randint(0, 40)}, mode),
    "toggle": ("jsonl", lambda i, R: {"i": i + 1, "marker": R.choice(["X", "-", "-", "-"])}, toggle),
    "filtcum": ("json", lambda i, R: {"id": i + 1, "name": R.choice(["ann", "bob", "cy"]), "age": R.randint(10, 40), "amount": R.randint(1, 20)}, filt_cum),
    "wincount": ("csv", lambda i, R: {"t": i + 1, "status": R.choice(["ok", "ok", "err"])}, win_count),
    "session": ("tsv", lambda i, R: {"user": R.choice(["u1", "u2"]) if R.random() < 0.4 else "u3", "gap": R.randint(0, 60)}, session),
    "cntkept": ("jsonl", lambda i, R: {"i": i + 1, "status": R.choice(["a", "b", "skip"]), "x": R.randint(-5, 5)}, cnt_kept),
}

# seg special: make level persistent-ish
def seg_rows(n, R):
    rows = []; hi = False
    for i in range(n):
        if R.random() < 0.25: hi = not hi
        rows.append({"t": i + 1, "level": round(R.uniform(1.1, 2.0) if hi else R.uniform(0.0, 0.9), 1)})
    return rows


def mk(name, n, seed):
    fmt, g, tr = SC[name]
    R = random.Random(seed)
    rows = seg_rows(n, R) if name == "seg" else [g(i, R) for i in range(n)]
    return rows


def rd(path, fmt):
    return list(db._read_rows(path, fmt))


def py(gen, mod, code):
    out = subprocess.run([PY, "-c", "import json,sys\nsys.path.insert(0,%r)\nfrom %s import DynamicPreprocessor as D\n%s" % (gen, mod, code)],
                         capture_output=True, text=True)
    if out.returncode: print(out.stderr)
    return json.loads(out.stdout)


def js(gen, mod, code):
    out = subprocess.run(["node", "-e", "const D=require(%s).DynamicPreprocessor;\n%s" % (json.dumps(os.path.join(gen, mod)), code)],
                         capture_output=True, text=True)
    if out.returncode: print(out.stderr)
    return json.loads(out.stdout)


def resume_py(gen, mod, cache, path, B, ks):
    got = []
    for k in ks:
        got += py(gen, mod, "out=[]\nit=D(%d, cache_dir=%r)(%r)\nfor r in it:\n  out.append(r)\n  if len(out)==%d: break\nprint(json.dumps(out))" % (B, cache, path, k))
    got += py(gen, mod, "print(json.dumps(list(D(%d, cache_dir=%r)(%r))))" % (B, cache, path))
    return got


def resume_js(gen, mod, cache, path, B, ks):
    got = []
    for k in ks:
        got += js(gen, mod, "const out=[];for(const r of D({buffer:%d,cache_dir:%s})(%s)){out.push(r);if(out.length===%d)break;}console.log(JSON.stringify(out))" % (B, json.dumps(cache), json.dumps(path), k))
    got += js(gen, mod, "console.log(JSON.stringify([...D({buffer:%d,cache_dir:%s})(%s)]))" % (B, json.dumps(cache), json.dumps(path)))
    return got


def check(name, nsample=int(os.environ.get("NS", 30))):
    fmt = SC[name][0]; tr = SC[name][2]
    d = os.path.join(ROOT, "w_" + name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d + "/sample")
    src = mk(name, nsample, 1); big = mk(name, 1500, 2)
    out = tr(src)
    write(d + "/sample/input." + fmt, src, fmt, list(src[0]))
    write(d + "/sample/output." + fmt, out, fmt, list(out[0]))
    write(d + "/big." + fmt, big, fmt, list(src[0]))
    truth = tr(big)
    write(d + "/truth." + fmt, truth, fmt, list(out[0]))
    truth = rd(d + "/truth." + fmt, fmt)
    for lang in ("python", "javascript"):
        r = subprocess.run([PY, GEN, "m", "--output", d + "/gen_" + lang, "--sample", d + "/sample", "--" + lang], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    spec = [l for l in open(d + "/gen_python/m/__init__.py") if l.startswith("SPEC")][0]
    exp = rd(d + "/sample/output." + fmt, fmt)
    bigp = d + "/big." + fmt
    sp = py(d + "/gen_python", "m", "print(json.dumps(list(D(3)(%r))))" % (d + "/sample/input." + fmt)) == exp
    res = {"sample": sp}
    bp = py(d + "/gen_python", "m", "print(json.dumps(list(D(1)(%r))))" % bigp)
    res["big_py"] = bp == truth
    res["buf_py"] = py(d + "/gen_python", "m", "print(json.dumps(list(D(100)(%r))))" % bigp) == bp
    bj = js(d + "/gen_javascript", "m", "console.log(JSON.stringify([...D({buffer:7})(%s)]))" % json.dumps(bigp))
    res["js==py"] = bj == bp
    ks = [1, 5, 17, 3, 100]
    res["res_py"] = resume_py(d + "/gen_python", "m", d + "/cpy", bigp, 4, ks) == bp
    res["res_js"] = resume_js(d + "/gen_javascript", "m", d + "/cjs", bigp, 2, ks) == bj
    ok = all(res.values())
    print("%-9s %s %s" % (name, "OK " if ok else "FAIL", "" if ok else res))
    if not ok:
        print("   ", spec[:1500])
        if not res["big_py"]:
            for a, b in zip(bp, truth):
                if a != b:
                    print("    got", a, "\n    exp", b); break
            print("   lens", len(bp), len(truth))
        if not res["js==py"]:
            for a, b in zip(bj, bp):
                if a != b:
                    print("    js", a, "\n    py", b); break


for n in sys.argv[1:] or list(SC):
    check(n)
