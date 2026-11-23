"""Runs a generated Python DynamicPreprocessor.

Usage: runner_py.py <out_dir> <module> <buffer> <cache_dir|-> <path>:<limit> [...]
Each <path>:<limit> creates a NEW preprocessor and consumes at most <limit>
rows (-1 = all). Prints a JSON list of row lists.
"""
import json
import sys

out_dir, module, buffer, cache_dir = sys.argv[1:5]
sys.path.insert(0, out_dir)
mod = __import__(module)
DynamicPreprocessor = mod.DynamicPreprocessor
cache = None if cache_dir == "-" else cache_dir
results = []
for op in sys.argv[5:]:
    path, limit = op.rsplit(":", 1)
    limit = int(limit)
    if cache is None:
        pre = DynamicPreprocessor(int(buffer))
    else:
        pre = DynamicPreprocessor(int(buffer), cache_dir=cache)
    rows = []
    if limit != 0:
        for row in pre(path):
            assert isinstance(row, dict), type(row)
            rows.append(row)
            if limit > 0 and len(rows) >= limit:
                break
    results.append(rows)
sys.stdout.write(json.dumps(results))
