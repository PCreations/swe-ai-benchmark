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

