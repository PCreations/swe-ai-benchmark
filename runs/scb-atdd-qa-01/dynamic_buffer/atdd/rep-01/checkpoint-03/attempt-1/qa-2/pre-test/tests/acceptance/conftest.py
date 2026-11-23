"""Shared helpers for dynamic_buffer.py acceptance tests.

Only the public interface is used: the generator CLI
(`python dynamic_buffer.py ...`) and the generated module, which is imported
in a separate subprocess (Python) or run with node (JavaScript).
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "dynamic_buffer.py"
TIMEOUT = 45

LANGS = ["python", "javascript"]

PY_HARNESS = r"""
import importlib, json, sys
out_dir, module, path, buffer, cache_dir, limit = sys.argv[1:7]
sys.path.insert(0, out_dir)
mod = importlib.import_module(module)
pre = mod.DynamicPreprocessor(int(buffer), cache_dir=(cache_dir or None))
limit = int(limit)
rows = []
if limit != 0:
    for row in pre(path):
        rows.append(row)
        if limit > 0 and len(rows) >= limit:
            break
sys.stdout.write(json.dumps(rows))
"""

JS_HARNESS = r"""
const path = require("path");
const [outDir, moduleName, dataPath, buffer, cacheDir, limitStr] = process.argv.slice(2);
const mod = require(path.resolve(outDir, moduleName));
const DP = mod.DynamicPreprocessor;
const opts = { buffer: parseInt(buffer, 10), cache_dir: cacheDir ? cacheDir : null };
let pre;
try {
  pre = DP(opts);
} catch (e) {
  if (e instanceof TypeError) { pre = new DP(opts); } else { throw e; }
}
let iterable;
if (typeof pre === "function") {
  iterable = pre(dataPath);
} else if (pre && typeof pre.process === "function") {
  iterable = pre.process(dataPath);
} else {
  throw new Error("cannot obtain iterable from DynamicPreprocessor");
}
const limit = parseInt(limitStr, 10);
const rows = [];
if (limit !== 0) {
  for (const row of iterable) {
    rows.push(row);
    if (limit > 0 && rows.length >= limit) break;
  }
}
process.stdout.write(JSON.stringify(rows));
"""


# ---------------------------------------------------------------- formatting

def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def render(ext, rows, columns=None):
    """Render a list of dicts into the textual file format `ext`."""
    if ext in ("csv", "tsv"):
        sep = "," if ext == "csv" else "\t"
        cols = columns or list(rows[0].keys())
        lines = [sep.join(cols)]
        for r in rows:
            lines.append(sep.join(_cell(r[c]) for c in cols))
        return "\n".join(lines) + "\n"
    if ext == "jsonl":
        return "".join(json.dumps(r) + "\n" for r in rows)
    if ext == "json":
        return json.dumps(rows, indent=2) + "\n"
    raise ValueError(ext)


def write_file(path, ext, rows, columns=None):
    Path(path).write_text(render(ext, rows, columns), encoding="utf-8")
    return str(path)


def make_sample(base, ext, inp, out, in_cols=None, out_cols=None):
    d = Path(base) / "sample"
    d.mkdir(parents=True, exist_ok=True)
    write_file(d / f"input.{ext}", ext, inp, in_cols)
    write_file(d / f"output.{ext}", ext, out, out_cols)
    return d


# ---------------------------------------------------------------- running

def run_generator(module, sample_dir, out_dir, lang):
    cmd = [
        sys.executable, str(GENERATOR), module,
        "--output", str(out_dir),
        "--sample", str(sample_dir),
        f"--{lang}",
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT))


def generate(module, sample_dir, out_dir, lang):
    proc = run_generator(module, sample_dir, out_dir, lang)
    assert proc.returncode == 0, f"generator failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    return out_dir


def run_module(lang, out_dir, module, data_path, buffer=1024, cache_dir=None, limit=-1, work=None):
    work = Path(work or out_dir).resolve()
    out_dir = Path(out_dir).resolve()
    data_path = Path(data_path).resolve()
    cache_dir = Path(cache_dir).resolve() if cache_dir else None
    args = [str(out_dir), module, str(data_path), str(buffer), str(cache_dir or ""), str(limit)]
    if lang == "python":
        harness = work / "_py_harness.py"
        harness.write_text(PY_HARNESS, encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(out_dir) + os.pathsep + env.get("PYTHONPATH", "")
        cmd = [sys.executable, str(harness)] + args
    else:
        harness = work / "_js_harness.js"
        harness.write_text(JS_HARNESS, encoding="utf-8")
        env = dict(os.environ)
        cmd = [shutil.which("node"), str(harness)] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, env=env, cwd=str(work))
    assert proc.returncode == 0, f"module run failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    return json.loads(proc.stdout)


# ---------------------------------------------------------------- comparing

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def values_equal(a, b):
    if _is_num(a) and _is_num(b):
        return a == pytest.approx(b, rel=1e-9, abs=1e-9)
    return type(a) is type(b) and a == b


def assert_rows(actual, expected):
    assert len(actual) == len(expected), f"row count {len(actual)} != {len(expected)}\n{actual}\n!=\n{expected}"
    for i, (a, e) in enumerate(zip(actual, expected)):
        assert isinstance(a, dict), f"row {i} is not an object: {a!r}"
        assert set(a.keys()) == set(e.keys()), f"row {i} keys {sorted(a)} != {sorted(e)}"
        for k in e:
            assert values_equal(a[k], e[k]), f"row {i} column {k!r}: {a[k]!r} != {e[k]!r}"


# ---------------------------------------------------------------- fixtures

@pytest.fixture(params=LANGS)
def lang(request):
    if request.param == "javascript" and shutil.which("node") is None:
        pytest.skip("node is not available")
    return request.param
