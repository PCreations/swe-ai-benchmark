"""Shared helpers for checkpoint 6 acceptance tests (no tests here)."""
import json
import os
import subprocess
import sys

from conftest import SITH, run_sith  # noqa: F401
from cp4_helpers import make_project, pos  # noqa: F401


def run_in(cwd, *args):
    return subprocess.run(
        [sys.executable, str(SITH), *[str(a) for a in args]],
        capture_output=True, text=True, cwd=str(cwd), timeout=120,
    )


def ok_json(r):
    assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
    assert r.stdout.endswith("\n")
    data = json.loads(r.stdout)
    assert isinstance(data, dict)
    return data


def single_list(data):
    assert len(data) == 1, data
    (value,) = data.values()
    assert isinstance(value, list)
    return value


def write_namespaces(path, namespaces):
    path.write_text(json.dumps(namespaces), encoding="utf-8")
    return path


def at(tmp_path, src, needle, occurrence=-1, offset=0, name="main.py"):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src, encoding="utf-8")
    line, col = pos(src, needle, occurrence, offset)
    return p, line, col


def at_end(tmp_path, src, name="main.py"):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src, encoding="utf-8")
    lines = src.split("\n")
    return p, len(lines), len(lines[-1])


def same_file(a, b):
    return os.path.normcase(os.path.realpath(a)) == \
        os.path.normcase(os.path.realpath(b))


def by_name(items):
    out = {}
    for c in items:
        out.setdefault(c["name"], c)
    return out
