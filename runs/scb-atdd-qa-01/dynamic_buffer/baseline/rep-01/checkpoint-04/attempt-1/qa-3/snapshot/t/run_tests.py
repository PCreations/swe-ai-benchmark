import csv, json, os, random, shutil, subprocess, sys, io

ROOT = os.path.dirname(os.path.abspath(__file__))
GEN = os.path.join(ROOT, "..", "dynamic_buffer.py")
PY = sys.executable
random.seed(7)

FIRST = ["Alice", "Bob", "Carol", "Dave", "Eve", "Frank", "Grace", "Heidi", "Ivan", "Judy"]
LAST = ["Smith", "Jones", "Brown", "Lee", "Martin"]
CITY = ["Paris", "London", "Berlin", "Rome"]


def mk_rows(n):
    rows = []
    for i in range(n):
        f, l = random.choice(FIRST), random.choice(LAST)
        rows.append({
            "id": i + 1,
            "first": f, "last": l,
            "email": "%s.%s@ex.com" % (f.lower(), l.lower()),
            "city": "  " + random.choice(CITY) + " ",
            "age": random.randint(15, 70),
            "temp_c": round(random.uniform(-10, 35), 1),
            "active": random.choice([True, False]),
            "score": random.randint(0, 100),
        })
    return rows


def transform(r):
    if not (r["active"] and r["age"] >= 21) and not r["score"] > 90:
        return None
    return {
        "id": r["id"],
        "full_name": r["first"] + " " + r["last"],
        "user": r["email"].split("@")[0],
        "city": r["city"].strip().upper(),
        "temp_f": round(r["temp_c"] * 1.8 + 32, 2),
        "tag": "v1",
        "ident": "U-" + str(r["id"]),
        "years": r["age"],
    }


def write(path, rows, fmt, cols):
    with open(path, "w", encoding="utf-8", newline="") as f:
        if fmt == "jsonl":
            for r in rows:
                f.write(json.dumps(r) + "\n")
        elif fmt == "json":
            json.dump(rows, f, indent=2)
        else:
            def s(v):
                if isinstance(v, bool):
                    return "true" if v else "false"
                if isinstance(v, float):
                    return "%.2f" % v if v != int(v) or True else str(v)
                return str(v)
            d = "," if fmt == "csv" else "\t"
            f.write(d.join(cols) + "\n")
            for r in rows:
                f.write(d.join(s(r[c]) for c in cols) + "\n")


def read_expected(path, fmt):
    sys.path.insert(0, os.path.join(ROOT, ".."))
    import dynamic_buffer as db
    return list(db._read_rows(path, fmt))


def run_py(gen, mod, code):
    env = dict(os.environ, PYTHONPATH=gen)
    out = subprocess.run([PY, "-c", "import json\nfrom %s import DynamicPreprocessor as D\n%s" % (mod, code)],
                         env=env, capture_output=True, text=True, cwd=ROOT)
    if out.returncode:
        print(out.stderr)
    return json.loads(out.stdout)


def run_js(gen, mod, code):
    out = subprocess.run(["node", "-e", "const D=require(%s).DynamicPreprocessor;\n%s" % (json.dumps(os.path.join(gen, mod)), code)],
                         capture_output=True, text=True, cwd=ROOT)
    if out.returncode:
        print(out.stderr)
    return json.loads(out.stdout)


def check(fmt):
    print("==", fmt)
    d = os.path.join(ROOT, "w_" + fmt)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d + "/sample")
    src = mk_rows(60)
    big = mk_rows(3000)
    in_cols = list(src[0])
    out_rows = [t for t in map(transform, src) if t]
    out_cols = list(out_rows[0])
    if fmt in ("csv", "tsv"):
        for r in src + big:
            r["temp_c"] = float("%.2f" % r["temp_c"])
        out_rows = [t for t in map(transform, src) if t]
        # emulate string output formatting
        for r in out_rows:
            r["temp_f"] = float("%.2f" % r["temp_f"])
    write(d + "/sample/input." + fmt, src, fmt, in_cols)
    write(d + "/sample/output." + fmt, out_rows, fmt, out_cols)
    write(d + "/big." + fmt, big, fmt, in_cols)
    for lang in ("python", "javascript"):
        r = subprocess.run([PY, GEN, "m_" + fmt, "--output", d + "/gen_" + lang, "--sample", d + "/sample", "--" + lang],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    spec_line = [l for l in open(d + "/gen_python/m_%s/__init__.py" % fmt) if l.startswith("SPEC")][0]
    print(spec_line[:2000])
    exp = read_expected(d + "/sample/output." + fmt, fmt)
    code_py = "print(json.dumps(list(D(7)(%r))))"
    code_js = "console.log(JSON.stringify([...D({buffer:7})(%s)]))"
    got_py = run_py(d + "/gen_python", "m_" + fmt, code_py % (d + "/sample/input." + fmt))
    got_js = run_js(d + "/gen_javascript", "m_" + fmt, code_js % json.dumps(d + "/sample/input." + fmt))
    print("sample reproduce py:", got_py == exp, " js:", got_js == exp)
    if got_py != exp:
        for a, b in zip(got_py, exp):
            if a != b:
                print(" py", a, "\n exp", b); break
    # big file: compare to ground truth
    bigp = d + "/big." + fmt
    truth = [t for t in map(transform, big) if t]
    write(d + "/truth." + fmt, truth, fmt, out_cols)
    truth = read_expected(d + "/truth." + fmt, fmt)
    bp = run_py(d + "/gen_python", "m_" + fmt, code_py % bigp)
    bj = run_js(d + "/gen_javascript", "m_" + fmt, code_js % json.dumps(bigp))
    print("big py==truth:", bp == truth, len(bp), len(truth), " js==py:", bj == bp)
    if bp != truth:
        bad = sum(1 for a, b in zip(bp, truth) if a != b)
        print("  mismatches", bad)
    # cache/resume
    cache = d + "/cache_py"
    k = 37
    a = run_py(d + "/gen_python", "m_" + fmt,
               "out=[]\nfor i,r in enumerate(D(5, cache_dir=%r)(%r)):\n  out.append(r)\n  if len(out)==%d: break\nprint(json.dumps(out))" % (cache, bigp, k))
    b = run_py(d + "/gen_python", "m_" + fmt, "print(json.dumps(list(D(5, cache_dir=%r)(%r))))" % (cache, bigp))
    c = run_py(d + "/gen_python", "m_" + fmt, "print(json.dumps(list(D(5, cache_dir=%r)(%r))))" % (cache, bigp))
    print("py resume:", a + b == bp, len(a), len(b), " full-cache:", c == bp)
    cache = d + "/cache_js"
    a = run_js(d + "/gen_javascript", "m_" + fmt,
               "const out=[];for(const r of D({buffer:5,cache_dir:%s})(%s)){out.push(r);if(out.length===%d)break;}console.log(JSON.stringify(out))" % (json.dumps(cache), json.dumps(bigp), k))
    b = run_js(d + "/gen_javascript", "m_" + fmt, "console.log(JSON.stringify([...new D({buffer:5,cache_dir:%s})(%s)]))" % (json.dumps(cache), json.dumps(bigp)))
    c = run_js(d + "/gen_javascript", "m_" + fmt, "console.log(JSON.stringify([...D({buffer:5,cache_dir:%s})(%s)]))" % (json.dumps(cache), json.dumps(bigp)))
    print("js resume:", a + b == bj, len(a), len(b), " full-cache:", c == bj)


for fmt in sys.argv[1:] or ["csv", "tsv", "jsonl", "json"]:
    check(fmt)
