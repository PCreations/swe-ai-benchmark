import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "dynamic_buffer.py"
TIMEOUT = 50

PY_CONSUMER = r"""
import json, sys
mod_name, path, buffer, cache_dir, limit = sys.argv[1:6]
mod = __import__(mod_name)
cache_dir = None if cache_dir == "-" else cache_dir
limit = int(limit)
pre = mod.DynamicPreprocessor(int(buffer), cache_dir=cache_dir)
rows = []
it = pre(path)
for row in it:
    assert isinstance(row, dict), type(row)
    rows.append(row)
    if limit >= 0 and len(rows) >= limit:
        break
if hasattr(it, "close"):
    it.close()
sys.stdout.write(json.dumps(rows))
"""

JS_CONSUMER = r"""
const path = require("path");
const [outDir, modName, file, buffer, cacheDir, limitS] = process.argv.slice(1);
const mod = require(path.resolve(outDir, modName));
const DP = mod.DynamicPreprocessor;
const opts = { buffer: parseInt(buffer, 10), cache_dir: cacheDir === "-" ? null : cacheDir };
let pre;
try { pre = DP(opts); } catch (e) {
  if (e instanceof TypeError) { pre = new DP(opts); } else { throw e; }
}
let iterable;
if (typeof pre === "function") iterable = pre(file);
else if (pre && typeof pre.process === "function") iterable = pre.process(file);
else throw new Error("cannot obtain iterable from DynamicPreprocessor");
const limit = parseInt(limitS, 10);
const rows = [];
for (const row of iterable) {
  rows.push(row);
  if (limit >= 0 && rows.length >= limit) break;
}
process.stdout.write(JSON.stringify(rows));
"""


def write_rows(path: Path, ext: str, rows, columns=None):
    """Write rows to a file. For csv/tsv rows are lists of strings with a header."""
    path = Path(path)
    if ext in ("csv", "tsv"):
        sep = "," if ext == "csv" else "\t"
        lines = [sep.join(columns)] + [sep.join(r) for r in rows]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    elif ext == "jsonl":
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
        )
    elif ext == "json":
        path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    else:
        raise ValueError(ext)
    return path


def make_sample(tmp_path: Path, ext, inp, out, in_cols=None, out_cols=None):
    sample = tmp_path / "sample"
    sample.mkdir(exist_ok=True)
    write_rows(sample / f"input.{ext}", ext, inp, in_cols)
    write_rows(sample / f"output.{ext}", ext, out, out_cols)
    return sample


def run_generator(module, out_dir, sample, lang):
    proc = subprocess.run(
        [sys.executable, str(GENERATOR), module, "--output", str(out_dir),
         "--sample", str(sample), f"--{lang}"],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
    )
    assert proc.returncode == 0, f"generator failed:\n{proc.stdout}\n{proc.stderr}"
    return proc


def consume(lang, out_dir, module, data_path, buffer=1024, cache_dir=None,
            limit=-1, cwd=None):
    cache = "-" if cache_dir is None else str(cache_dir)
    if lang == "python":
        env = dict(os.environ)
        env["PYTHONPATH"] = str(out_dir) + os.pathsep + env.get("PYTHONPATH", "")
        cmd = [sys.executable, "-c", PY_CONSUMER, module, str(data_path),
               str(buffer), cache, str(limit)]
    else:
        env = dict(os.environ)
        cmd = ["node", "-e", JS_CONSUMER, str(out_dir), module, str(data_path),
               str(buffer), cache, str(limit)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          env=env, cwd=str(cwd) if cwd else None)
    assert proc.returncode == 0, f"consumer failed:\n{proc.stdout}\n{proc.stderr}"
    return json.loads(proc.stdout)


LANGS = [
    "python",
    pytest.param("javascript", marks=pytest.mark.skipif(
        shutil.which("node") is None, reason="node not available")),
]


@pytest.fixture(params=LANGS)
def lang(request):
    return request.param


class Gen:
    def __init__(self, tmp_path, lang):
        self.tmp_path = tmp_path
        self.lang = lang
        self.out = tmp_path / "gen"
        self.module = "dyna"

    def build(self, ext, inp, out, in_cols=None, out_cols=None, module="dyna"):
        self.module = module
        sample = make_sample(self.tmp_path, ext, inp, out, in_cols, out_cols)
        run_generator(module, self.out, sample, self.lang)
        return self

    def data(self, name, ext, rows, cols=None):
        d = self.tmp_path / "data"
        d.mkdir(exist_ok=True)
        return write_rows(d / name, ext, rows, cols)

    def run(self, path, **kw):
        return consume(self.lang, self.out, self.module, path, **kw)


@pytest.fixture
def gen(tmp_path, lang):
    return Gen(tmp_path, lang)
