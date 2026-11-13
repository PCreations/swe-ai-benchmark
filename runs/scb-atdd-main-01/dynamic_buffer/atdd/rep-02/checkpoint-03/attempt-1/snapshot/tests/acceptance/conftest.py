import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "dynamic_buffer.py"
TIMEOUT = 50

PY_RUNNER = textwrap.dedent(
    """
    import json, sys
    outdir, module, path, buffer, cache_dir, limit = sys.argv[1:7]
    sys.path.insert(0, outdir)
    mod = __import__(module)
    DP = mod.DynamicPreprocessor
    cache_dir = None if cache_dir == "-" else cache_dir
    limit = int(limit)
    pre = DP(int(buffer), cache_dir=cache_dir)
    rows = []
    for row in pre(path):
        if not isinstance(row, dict):
            raise SystemExit("row is not a dict: %r" % (row,))
        rows.append(row)
        if limit >= 0 and len(rows) >= limit:
            break
    sys.stdout.write(json.dumps(rows))
    """
)

JS_RUNNER = textwrap.dedent(
    """
    const path = require("path");
    const [outdir, moduleName, file, buffer, cacheDir, limitS] = JSON.parse(process.env.DB_RUNNER_ARGS);
    const mod = require(path.resolve(outdir, moduleName));
    const DP = mod.DynamicPreprocessor;
    const opts = { buffer: parseInt(buffer, 10), cache_dir: cacheDir === "-" ? null : cacheDir };
    let pre;
    try { pre = DP(opts); } catch (e) { pre = new DP(opts); }
    if (pre === undefined || pre === null) { pre = new DP(opts); }
    let iterable;
    if (typeof pre === "function") iterable = pre(file);
    else if (typeof pre.process === "function") iterable = pre.process(file);
    else iterable = pre;
    const limit = parseInt(limitS, 10);
    const rows = [];
    for (const row of iterable) {
      rows.push(row);
      if (limit >= 0 && rows.length >= limit) break;
    }
    process.stdout.write(JSON.stringify(rows));
    """
)


def write_sample(dirpath, ext, input_text, output_text):
    dirpath = Path(dirpath)
    dirpath.mkdir(parents=True, exist_ok=True)
    (dirpath / f"input.{ext}").write_text(input_text, encoding="utf-8")
    (dirpath / f"output.{ext}").write_text(output_text, encoding="utf-8")
    return dirpath


def generate(sample_dir, outdir, module="dyna", lang="python"):
    flag = "--python" if lang == "python" else "--javascript"
    proc = subprocess.run(
        [sys.executable, str(GENERATOR), module, "--output", str(outdir),
         "--sample", str(sample_dir), flag],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
    )
    assert proc.returncode == 0, f"generator failed:\n{proc.stdout}\n{proc.stderr}"
    return Path(outdir)


def run_module(outdir, path, module="dyna", buffer=1024, cache_dir=None,
               limit=-1, lang="python", tmp=None):
    args = [str(outdir), module, str(path), str(buffer),
            "-" if cache_dir is None else str(cache_dir), str(limit)]
    if lang == "python":
        cmd = [sys.executable, "-c", PY_RUNNER] + args
    else:
        node = shutil.which("node")
        if node is None:
            pytest.skip("node not available")
        cmd = [node, "-e", JS_RUNNER]
    env = dict(os.environ)
    env["DB_RUNNER_ARGS"] = json.dumps(args)
    env["PYTHONPATH"] = str(outdir) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(outdir), env=env)
    assert proc.returncode == 0, f"module run failed:\n{proc.stdout}\n{proc.stderr}"
    return json.loads(proc.stdout)


@pytest.fixture(params=["python", "javascript"])
def lang(request):
    if request.param == "javascript" and shutil.which("node") is None:
        pytest.skip("node not available")
    return request.param


def approx_rows(rows):
    """Wrap numeric float values with pytest.approx for comparison."""
    out = []
    for r in rows:
        out.append({k: (pytest.approx(v) if isinstance(v, float) else v)
                    for k, v in r.items()})
    return out
