import glob, json, os, shutil, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
GEN = os.path.join(ROOT, "dynamic_buffer.py")
OUT = os.path.join(ROOT, "xt", "work")

def canon(rows):
    return [json.dumps(r, sort_keys=True) for r in rows]

def pyrun(gen, path, buf=5):
    code = "import json,sys\nsys.path.insert(0,%r)\nfrom m import DynamicPreprocessor as D\nprint(json.dumps(list(D(%d)(%r))))" % (gen, buf, path)
    return json.loads(subprocess.check_output([PY, "-c", code]))

def build_cpp(gen):
    exe = os.path.join(gen, "h")
    subprocess.check_call(["clang++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-DMODNS=m", "-I", os.path.join(gen, "m"),
                           os.path.join(ROOT, "xt", "harness.cpp"), os.path.join(gen, "m", "dynamic_preprocessor.cpp"), "-o", exe])
    return exe

def cpprun(exe, cache, path, n=-1, buf=4):
    return json.loads(subprocess.check_output([exe, cache, path, str(n), str(buf)]))

dirs = sorted(d for d in glob.glob(os.path.join(ROOT, "t*", "w_*")) if os.path.isdir(os.path.join(d, "sample")))
only = sys.argv[1:]
for d in dirs:
    name = os.path.basename(os.path.dirname(d)) + "/" + os.path.basename(d)
    if only and not any(o in name for o in only):
        continue
    big = [p for p in glob.glob(os.path.join(d, "big.*"))][0]
    w = os.path.join(OUT, name.replace("/", "_"))
    shutil.rmtree(w, ignore_errors=True)
    for lang in ("python", "cpp"):
        subprocess.check_call([PY, GEN, "m", "--output", os.path.join(w, lang), "--sample", os.path.join(d, "sample"), "--" + lang])
    ref = canon(pyrun(os.path.join(w, "python"), big))
    exe = build_cpp(os.path.join(w, "cpp"))
    res = {}
    full = canon(cpprun(exe, "-", big))
    res["full"] = full == ref
    res["buf1"] = canon(cpprun(exe, "-", big, -1, 1)) == ref
    cache = os.path.join(w, "cache")
    got = []
    for k in (1, 5, 17, 3, 100):
        got += cpprun(exe, cache, big, k, 4)
    got += cpprun(exe, cache, big, -1, 4)
    res["resume"] = canon(got) == ref
    res["replay"] = canon(cpprun(exe, cache, big)) == ref
    ok = all(res.values())
    print("%-20s %s %s" % (name, "OK" if ok else "FAIL", "" if ok else res), flush=True)
    if not res["full"]:
        for a, b in zip(full, ref):
            if a != b:
                print("  cpp", a, "\n  py ", b); break
        print("  lens", len(full), len(ref))
