import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "dynamic_buffer.py"
SAMPLES = HERE / "samples"
TIMEOUT = 50

NODE = shutil.which("node")
LANGS = ["python", pytest.param("javascript", marks=pytest.mark.skipif(NODE is None, reason="node not available"))]

CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
CARGO = shutil.which("cargo")
NATIVE_LANGS = [
    pytest.param("cpp", marks=pytest.mark.skipif(CXX is None, reason="no C++ compiler available")),
    pytest.param("rust", marks=pytest.mark.skipif(CARGO is None, reason="cargo not available")),
]
BUILD_TIMEOUT = 55
_BUILD_ROOT = None
_BUILT = {}


def _build_root():
    global _BUILD_ROOT
    if _BUILD_ROOT is None:
        _BUILD_ROOT = Path(tempfile.mkdtemp(prefix="dyna_native_"))
    return _BUILD_ROOT


def _hash_dir(d, extra):
    h = hashlib.sha256(extra.encode())
    for root, dirs, names in sorted(os.walk(d)):
        dirs[:] = sorted(x for x in dirs if x != "target")
        for n in sorted(names):
            p = Path(root) / n
            h.update(str(p.relative_to(d)).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def build_native(lang, out_dir, module):
    """Compile the generated C++/Rust module together with our harness; return the binary path."""
    mod_dir = Path(out_dir) / module
    key = _hash_dir(mod_dir, lang + ":" + module)
    if key in _BUILT:
        return _BUILT[key]
    bdir = _build_root() / key[:20]
    bdir.mkdir(parents=True, exist_ok=True)
    if lang == "cpp":
        exe = bdir / "runner"
        cmd = [CXX, "-std=c++17", "-O1", f"-DDYNA_NS={module}", "-I", str(mod_dir),
               str(HERE / "runner_cpp.cpp"), str(mod_dir / "dynamic_preprocessor.cpp"), "-o", str(exe)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=BUILD_TIMEOUT, cwd=str(bdir))
        assert proc.returncode == 0, f"C++ build failed:\n{proc.stdout}\n{proc.stderr}"
    else:
        (bdir / "src").mkdir(exist_ok=True)
        (bdir / "Cargo.toml").write_text(
            "[package]\nname = \"dyna_harness\"\nversion = \"0.1.0\"\nedition = \"2021\"\n\n"
            "[workspace]\n\n[dependencies]\n"
            f"{module} = {{ path = {json.dumps(str(mod_dir))} }}\n", encoding="utf-8")
        main = (HERE / "runner_rs_main.rs").read_text(encoding="utf-8").replace("DYNA_NS", module)
        (bdir / "src" / "main.rs").write_text(main, encoding="utf-8")
        env = dict(os.environ)
        env["CARGO_TARGET_DIR"] = str(_build_root() / ("cargo_target_" + key[:8]))
        proc = subprocess.run([CARGO, "build", "--offline", "-q"], capture_output=True, text=True,
                              timeout=BUILD_TIMEOUT, cwd=str(bdir), env=env)
        assert proc.returncode == 0, f"cargo build failed:\n{proc.stdout}\n{proc.stderr}"
        exe = Path(env["CARGO_TARGET_DIR"]) / "debug" / ("dyna_harness.exe" if os.name == "nt" else "dyna_harness")
    assert exe.is_file()
    _BUILT[key] = exe
    return exe


def generate(module, sample, out_dir, lang):
    sample_dir = SAMPLES / sample if not os.path.isabs(str(sample)) else Path(sample)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), module, "--output", str(out_dir),
         "--sample", str(sample_dir), "--" + lang],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(out_dir.parent),
    )
    assert proc.returncode == 0, f"generator failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    if lang == "python":
        assert (out_dir / module / "__init__.py").is_file()
    elif lang == "cpp":
        assert (out_dir / module / "dynamic_preprocessor.h").is_file()
        assert (out_dir / module / "dynamic_preprocessor.cpp").is_file()
    elif lang == "rust":
        assert (out_dir / module / "Cargo.toml").is_file()
        assert (out_dir / module / "src" / "lib.rs").is_file()
    return proc


def run(lang, out_dir, module, ops, buffer=1024, cache_dir=None, reuse=False):
    """ops: list of (path, limit). Each op uses a fresh preprocessor instance
    (native targets only: reuse=True reuses one instance, calling open() per op)."""
    args = [str(out_dir), module, str(buffer), "-" if cache_dir is None else str(cache_dir)]
    args += [f"{p}:{lim}" for p, lim in ops]
    if lang == "python":
        cmd = [sys.executable, str(HERE / "runner_py.py")] + args
    elif lang in ("cpp", "rust"):
        cmd = [str(build_native(lang, out_dir, module))] + args[2:]
    else:
        cmd = [NODE, str(HERE / "runner_js.js")] + args
    env = dict(os.environ, DYNA_REUSE="1" if reuse else "0")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT,
                          cwd=str(out_dir.parent), env=env)
    assert proc.returncode == 0, f"runner failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout)


def run_all(lang, out_dir, module, path, buffer=1024, cache_dir=None):
    return run(lang, out_dir, module, [(path, -1)], buffer, cache_dir)[0]


def write_csv(path, header, rows, delimiter=","):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(delimiter.join(header) + "\n")
        for r in rows:
            f.write(delimiter.join(str(v) for v in r) + "\n")


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def write_json(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2)


def read_sample_output(sample):
    d = SAMPLES / sample
    (p,) = [x for x in d.iterdir() if x.name.startswith("output.")]
    ext = p.suffix[1:]
    if ext in ("csv", "tsv"):
        with open(p, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f, delimiter="," if ext == "csv" else "\t"))
    if ext == "jsonl":
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return json.loads(p.read_text(encoding="utf-8"))


def assert_rows_equal(actual, expected):
    assert len(actual) == len(expected), f"{len(actual)} rows != {len(expected)} rows\n{actual}\n{expected}"
    for a, e in zip(actual, expected):
        assert set(a) == set(e), f"keys differ: {sorted(a)} vs {sorted(e)}"
        for k in e:
            if isinstance(e[k], float) and not isinstance(a[k], bool):
                assert a[k] == pytest.approx(e[k]), (k, a, e)
            else:
                assert a[k] == e[k] and type(a[k]) is type(e[k]) or (
                    isinstance(e[k], (int, float)) and not isinstance(e[k], bool)
                    and isinstance(a[k], (int, float)) and not isinstance(a[k], bool)
                    and a[k] == pytest.approx(e[k])
                ), (k, a, e)
