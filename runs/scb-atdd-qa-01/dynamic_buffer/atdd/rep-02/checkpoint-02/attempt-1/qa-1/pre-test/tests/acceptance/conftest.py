import csv
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "dynamic_buffer.py"
SAMPLES = HERE / "samples"
TIMEOUT = 50

NODE = shutil.which("node")
LANGS = ["python", pytest.param("javascript", marks=pytest.mark.skipif(NODE is None, reason="node not available"))]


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
    return proc


def run(lang, out_dir, module, ops, buffer=1024, cache_dir=None):
    """ops: list of (path, limit). Each op uses a fresh preprocessor instance."""
    args = [str(out_dir), module, str(buffer), "-" if cache_dir is None else str(cache_dir)]
    args += [f"{p}:{lim}" for p, lim in ops]
    if lang == "python":
        cmd = [sys.executable, str(HERE / "runner_py.py")] + args
    else:
        cmd = [NODE, str(HERE / "runner_js.js")] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(out_dir.parent))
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
